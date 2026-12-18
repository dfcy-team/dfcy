from django.db import migrations, models


class AllowBrandExpense(migrations.AlterField):
    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor != "mysql":
            return super().database_forwards(app_label, schema_editor, from_state, to_state)
        # Only nullability changes. Retain the live store foreign key throughout.
        model = from_state.apps.get_model(app_label, self.model_name)
        if self.allow_migrate_model(schema_editor.connection.alias, model):
            field = to_state.apps.get_model(app_label, self.model_name)._meta.get_field(self.name)
            quote = schema_editor.quote_name
            nullable = "NULL" if field.null else "NOT NULL"
            schema_editor.execute(
                f"ALTER TABLE {quote(model._meta.db_table)} MODIFY {quote(field.column)} "
                f"{field.db_type(schema_editor.connection)} {nullable}, ALGORITHM=INPLACE, LOCK=NONE"
            )


class Migration(migrations.Migration):
    dependencies = [("sales_management", "0007_registration_and_aftersales_permissions")]
    operations = [
        AllowBrandExpense(
            model_name="orderregistration", name="store",
            field=models.ForeignKey(null=True, on_delete=models.PROTECT, to="masterdata.storemaster"),
        ),
    ]
