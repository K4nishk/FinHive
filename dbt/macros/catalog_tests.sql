{#
  Catalog tests: assert on what the applied migrations actually built, read from
  the Postgres catalogs. They exist because an enforced contract on an empty
  test database proves names and types but NOT constraints: a table created
  `... NOT NULL` is happy to hold zero rows, so a migration that drops NOT NULL,
  a UNIQUE, a foreign key or a CHECK would pass every row-level test.

  Each test returns the rows that FAIL (dbt convention): a row means a contract
  the migrations no longer keep. All of them run against the source table, so a
  change in a migration is caught at the source, before any staging model builds.
#}

{% test catalog_data_type(model, column_name, data_type) %}
  {#- exact type including precision, e.g. numeric(5,2); the contract check alone
      compares type families only. -#}
  select a.attname as column_name, format_type(a.atttypid, a.atttypmod) as actual
  from pg_attribute a
  join pg_class c on c.oid = a.attrelid
  join pg_namespace n on n.oid = c.relnamespace
  where n.nspname = '{{ model.schema }}' and c.relname = '{{ model.identifier }}'
    and a.attname = '{{ column_name }}' and a.attnum > 0 and not a.attisdropped
    and format_type(a.atttypid, a.atttypmod) <> '{{ data_type }}'
  union all
  select '{{ column_name }}', 'column does not exist'
  where not exists (
    select 1 from pg_attribute a
    join pg_class c on c.oid = a.attrelid
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = '{{ model.schema }}' and c.relname = '{{ model.identifier }}'
      and a.attname = '{{ column_name }}' and a.attnum > 0 and not a.attisdropped
  )
{% endtest %}

{% test catalog_not_null(model, column_name) %}
  select a.attname as column_name
  from pg_attribute a
  join pg_class c on c.oid = a.attrelid
  join pg_namespace n on n.oid = c.relnamespace
  where n.nspname = '{{ model.schema }}' and c.relname = '{{ model.identifier }}'
    and a.attname = '{{ column_name }}' and a.attnum > 0 and not a.attisdropped
    and not a.attnotnull
{% endtest %}

{% test catalog_nullable(model, column_name) %}
  {#- the other direction: a column the contract says may be NULL must not have
      silently become NOT NULL -#}
  select a.attname as column_name
  from pg_attribute a
  join pg_class c on c.oid = a.attrelid
  join pg_namespace n on n.oid = c.relnamespace
  where n.nspname = '{{ model.schema }}' and c.relname = '{{ model.identifier }}'
    and a.attname = '{{ column_name }}' and a.attnum > 0 and not a.attisdropped
    and a.attnotnull
{% endtest %}

{% test catalog_unique_key(model, columns, primary=false) %}
  {#- a PRIMARY KEY (primary=true) or UNIQUE constraint over exactly these columns -#}
  select 'no {{ "primary key" if primary else "unique constraint" }} on ({{ columns | join(", ") }})' as missing
  where not exists (
    select 1
    from pg_constraint k
    join pg_class c on c.oid = k.conrelid
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = '{{ model.schema }}' and c.relname = '{{ model.identifier }}'
      and k.contype = '{{ "p" if primary else "u" }}'
      and (select array_agg(a.attname::text)
           from pg_attribute a
           where a.attrelid = k.conrelid and a.attnum = any (k.conkey))
          @> array[{% for col in columns %}'{{ col }}'{{ "," if not loop.last }}{% endfor %}]::text[]
      and (select array_agg(a.attname::text)
           from pg_attribute a
           where a.attrelid = k.conrelid and a.attnum = any (k.conkey))
          <@ array[{% for col in columns %}'{{ col }}'{{ "," if not loop.last }}{% endfor %}]::text[]
  )
{% endtest %}

{% test catalog_foreign_key(model, columns, to_table, to_columns) %}
  select 'no foreign key ({{ columns | join(", ") }}) -> {{ to_table }} ({{ to_columns | join(", ") }})' as missing
  where not exists (
    select 1
    from pg_constraint k
    join pg_class c on c.oid = k.conrelid
    join pg_namespace n on n.oid = c.relnamespace
    join pg_class rc on rc.oid = k.confrelid
    where n.nspname = '{{ model.schema }}' and c.relname = '{{ model.identifier }}'
      and k.contype = 'f' and rc.relname = '{{ to_table }}'
      and (select array_agg(a.attname::text order by u.ord)
           from unnest(k.conkey) with ordinality as u(attnum, ord)
           join pg_attribute a on a.attrelid = k.conrelid and a.attnum = u.attnum)
          = array[{% for col in columns %}'{{ col }}'{{ "," if not loop.last }}{% endfor %}]::text[]
      and (select array_agg(a.attname::text order by u.ord)
           from unnest(k.confkey) with ordinality as u(attnum, ord)
           join pg_attribute a on a.attrelid = k.confrelid and a.attnum = u.attnum)
          = array[{% for col in to_columns %}'{{ col }}'{{ "," if not loop.last }}{% endfor %}]::text[]
  )
{% endtest %}

{% test catalog_check_in(model, column, values) %}
  {#- a CHECK constraint that names the column and every allowed value -#}
  select 'no CHECK on {{ column }} allowing {{ values | join(", ") }}' as missing
  where not exists (
    select 1
    from pg_constraint k
    join pg_class c on c.oid = k.conrelid
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = '{{ model.schema }}' and c.relname = '{{ model.identifier }}'
      and k.contype = 'c'
      and pg_get_constraintdef(k.oid) like '%{{ column }}%'
      {% for v in values %}and pg_get_constraintdef(k.oid) like '%''{{ v }}''%'
      {% endfor %}
  )
{% endtest %}

{% test composite_relationships(model, columns, to_model, to_columns) %}
  {#- the multi-column version of dbt's `relationships`: every child row whose
      key is fully non-null must have a parent row -#}
  select child.*
  from {{ model }} as child
  where {% for c in columns %}child.{{ c }} is not null{{ " and " if not loop.last }}{% endfor %}
    and not exists (
      select 1 from {{ ref(to_model) }} as parent
      where {% for c in columns %}parent.{{ to_columns[loop.index0] }} = child.{{ c }}{{ " and " if not loop.last }}{% endfor %}
    )
{% endtest %}
