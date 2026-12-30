from django.db import migrations

FORWARD_SQL = "\nLOCK TABLE public.enterprise_configurationchangelog\nIN SHARE ROW EXCLUSIVE MODE;\n\nCREATE FUNCTION public.secure360_guard_configuration_audit()\nRETURNS trigger\nLANGUAGE plpgsql\nSET search_path = pg_catalog, public\nAS $function$\nBEGIN\n\n    RAISE EXCEPTION\n        'Configuration audit history is append-only: % prohibited',\n        TG_OP\n        USING ERRCODE = '23514';\n\n    RETURN NULL;\n\nEND;\n$function$;\n\nCREATE TRIGGER secure360_configuration_audit_no_mutation\nBEFORE UPDATE OR DELETE\nON public.enterprise_configurationchangelog\nFOR EACH ROW\nEXECUTE FUNCTION public.secure360_guard_configuration_audit();\n\nCREATE TRIGGER secure360_configuration_audit_no_truncate\nBEFORE TRUNCATE\nON public.enterprise_configurationchangelog\nFOR EACH STATEMENT\nEXECUTE FUNCTION public.secure360_guard_configuration_audit();\n\nALTER TABLE public.enterprise_configurationchangelog\nENABLE ALWAYS TRIGGER secure360_configuration_audit_no_mutation;\n\nALTER TABLE public.enterprise_configurationchangelog\nENABLE ALWAYS TRIGGER secure360_configuration_audit_no_truncate;\n"

REVERSE_SQL = '\nDROP TRIGGER secure360_configuration_audit_no_truncate\nON public.enterprise_configurationchangelog;\n\nDROP TRIGGER secure360_configuration_audit_no_mutation\nON public.enterprise_configurationchangelog;\n\nDROP FUNCTION public.secure360_guard_configuration_audit();\n'

class Migration(migrations.Migration):

    atomic = True

    dependencies = [
        ('enterprise', '0017_harden_critical_configuration_types'),
    ]

    operations = [
        migrations.RunSQL(
            sql=FORWARD_SQL,
            reverse_sql=REVERSE_SQL,
        ),
    ]
