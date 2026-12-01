from alembic import context

config = context.config
connection = config.attributes['connection']
context.configure(connection=connection, version_table_schema=config.get_main_option('schema'))
with context.begin_transaction():
    context.run_migrations()
