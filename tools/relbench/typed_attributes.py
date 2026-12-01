"""Compile one bounded entity-attribute view from schema types alone."""
import re


SURROGATE_ID_RE = re.compile(r'(?:^accountid$|.*_(?:id|guid|uuid)$|.*guid$)', re.I)
HIGH_CARD_TEXT_RE = re.compile(
    r'(?:title|summar|desc|body|text|criteria|about|url|link|website|address|zip|postal|displayname|^name$|_name$)',
    re.I,
)


def schema_columns(schema):
    import pyarrow as pa

    def kind(dtype):
        if pa.types.is_dictionary(dtype):
            dtype = dtype.value_type
        if pa.types.is_boolean(dtype):
            return 'boolean'
        if pa.types.is_integer(dtype) or pa.types.is_floating(dtype) or pa.types.is_decimal(dtype):
            return 'numeric'
        if pa.types.is_timestamp(dtype) or pa.types.is_date(dtype):
            return 'date'
        if pa.types.is_string(dtype) or pa.types.is_large_string(dtype):
            return 'string'
        return 'other'
    return [(field.name, kind(field.type)) for field in schema]


def ident(name):
    if not isinstance(name, str) or not name or '\x00' in name:
        raise ValueError('SQL identifier must be a nonempty string without NUL')
    return '"' + name.replace('"', '""') + '"'


def is_surrogate_id(column):
    return bool(SURROGATE_ID_RE.match(str(column).strip()))


def compile_view(table, entity_key, seed_key, time_column, foreign_keys, columns,
                 expanded=False, max_features=100, clean_typed=False):
    """Return SQL and stable output names; no values, labels or task names.

    ``columns`` contains (name, kind), where kind is numeric/date/string/other.
    Only public entity attributes enter this view. String hashes encode equality
    deterministically; they are ordinary numeric features for the fixed learner.
    When ``clean_typed`` is enabled, surrogate IDs (e.g. ``accountid``, ``*_id``)
    are excluded and string attributes emit presence + character length, gating
    deterministic MD5 equality codes strictly to short code-like strings (<=32 chars).
    """
    if max_features < 1:
        raise ValueError('at least one feature must be allowed')
    excluded = {entity_key.lower(), *(key.lower() for key in foreign_keys)}
    if len({name.lower() for name, _ in columns}) != len(columns):
        raise ValueError('database column names must be unique after lowercasing')
    used, base, extra = set(), [], []

    def add(destination, expression, prefix, column):
        stem = prefix + re.sub('[^a-z0-9_]', '_', column)
        name, nonce = stem[:63], 0
        while name in used:
            nonce += 1
            suffix = '_' + str(nonce)
            name = stem[:63 - len(suffix)] + suffix
        used.add(name)
        destination.append((name, expression))

    for raw, kind in columns:
        column = raw.lower()
        if column in excluded:
            continue
        if clean_typed and is_surrogate_id(column):
            continue
        value = 'e.' + ident(column)
        if kind == 'boolean':
            add(base, f'CASE WHEN {value} THEN 1.0 WHEN {value} IS FALSE THEN 0.0 ELSE NULL END', 'num_', column)
        elif kind == 'numeric':
            add(base, f'{value}::double precision', 'num_', column)
        elif kind == 'date':
            add(base, f'extract(epoch FROM (s.seed_time - {value})) / 86400.0', 'age_', column)
        elif expanded and kind == 'string':
            if clean_typed:
                add(extra, f"CASE WHEN {value} IS NULL OR btrim({value}::text) = '' THEN 0.0 ELSE 1.0 END",
                    'has_', column)
                add(extra, f'char_length({value}::text)::double precision', 'len_', column)
                if not HIGH_CARD_TEXT_RE.search(column):
                    encoded = (f"CASE WHEN {value} IS NULL OR btrim({value}::text) = '' "
                               f"OR char_length({value}::text) > 32 THEN NULL ELSE "
                               f"(('x' || substr(md5({value}::text), 1, 16))::bit(64)::bigint)::double precision "
                               '/ 9223372036854775808.0 END')
                    add(extra, encoded, 'cat_', column)
            else:
                # MD5 is stable across query/audit schemas, databases and processes;
                # NULL stays missing. No category dictionary or label statistic is
                # fit on validation or on a future table snapshot.
                encoded = (f"CASE WHEN {value} IS NULL THEN NULL ELSE "
                           f"(('x' || substr(md5({value}::text), 1, 16))::bit(64)::bigint)::double precision "
                           '/ 9223372036854775808.0 END')
                add(extra, encoded, 'cat_', column)
                add(extra, f'char_length({value}::text)::double precision', 'len_', column)
    features = (base + extra)[:max_features]
    if not features:
        features = [('constant', '0.0::double precision')]
    join = f'e.{ident(entity_key.lower())} = s.{ident(seed_key.lower())}'
    if time_column:
        join += f' AND e.{ident(time_column.lower())} <= s.seed_time'
    expressions = ', '.join(f'{value} AS {ident(name)}' for name, value in features)
    sql = (f'SELECT s.{ident(seed_key.lower())}, s.seed_time, {expressions} '
           f'FROM {{seeds}} s LEFT JOIN {ident(table.lower())} e ON {join}')
    return sql, [name for name, _ in features]


def filter_typed_columns(xtrain, max_cat_distinct=64):
    """Filter constant or high-cardinality hashed columns using training values only."""
    kept, dropped = [], []
    for c in xtrain.columns:
        if xtrain[c].nunique(dropna=False) <= 1:
            dropped.append((c, 'constant_on_train'))
            continue
        if str(c).startswith('cat_') and xtrain[c].nunique(dropna=True) > max_cat_distinct:
            dropped.append((c, 'high_cardinality_hash'))
            continue
        kept.append(c)
    return kept, dropped


def project_columns(sql, seed_key, keep):
    columns = ', '.join('q.' + ident(name) for name in keep)
    if not keep:
        columns = '0.0::double precision AS constant'
    return f'SELECT q.{ident(seed_key)}, q.seed_time, {columns} FROM ({sql}) q'
