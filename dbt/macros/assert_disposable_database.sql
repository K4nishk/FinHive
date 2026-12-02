{% macro assert_disposable_database() %}
  {#- Runs before every dbt run/build. A model build creates tables in DBT_SCHEMA and
      the catalog tests read the source schema; neither belongs on the dev ledger. -#}
  {% if not (target.dbname.endswith('_test') or target.dbname.endswith('_scratch') or target.dbname.endswith('_ci')) %}
    {{ exceptions.raise_compiler_error("Refusing to run against database '" ~ target.dbname ~ "': the name must end in _test, _scratch or _ci. See dbt/README.md.") }}
  {% endif %}
{% endmacro %}
