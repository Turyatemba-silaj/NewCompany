from django.db import migrations


FORWARD_SQL = '\n\nLOCK TABLE\n    public.enterprise_configurationcategory,\n    public.enterprise_configurationdefinition\nIN SHARE ROW EXCLUSIVE MODE;\n\nCREATE FUNCTION public.secure360_guard_critical_definition()\nRETURNS trigger\nLANGUAGE plpgsql\nSET search_path = pg_catalog, public\nAS $function$\nBEGIN\n\n    IF TG_OP = \'DELETE\' THEN\n\n        IF OLD.key IN (\'attendance.verification_required\', \'biometric.device_authentication_required\', \'finance.payment_reference_required\', \'finance.payroll_approval_required\', \'finance.verified_attendance_required\', \'hr.employee_verification_required\', \'hr.transfer_approval_required\', \'integration.encrypted_transport_required\', \'security.audit_logging_required\', \'security.idempotency_required\', \'security.scope_enforcement_required\', \'security.session_timeout_minutes\', \'workflow.distinct_actors_required\', \'workflow.prevent_self_approval\') THEN\n            RAISE EXCEPTION\n                \'Mandatory configuration cannot be deleted\'\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        RETURN OLD;\n\n    END IF;\n\n    IF TG_OP = \'UPDATE\' THEN\n\n        IF OLD.key IN (\'attendance.verification_required\', \'biometric.device_authentication_required\', \'finance.payment_reference_required\', \'finance.payroll_approval_required\', \'finance.verified_attendance_required\', \'hr.employee_verification_required\', \'hr.transfer_approval_required\', \'integration.encrypted_transport_required\', \'security.audit_logging_required\', \'security.idempotency_required\', \'security.scope_enforcement_required\', \'security.session_timeout_minutes\', \'workflow.distinct_actors_required\', \'workflow.prevent_self_approval\')\n           AND NEW.key IS DISTINCT FROM OLD.key\n        THEN\n            RAISE EXCEPTION\n                \'Mandatory configuration cannot be renamed\'\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        IF OLD.key IN (\'attendance.verification_required\', \'biometric.device_authentication_required\', \'finance.payment_reference_required\', \'finance.payroll_approval_required\', \'finance.verified_attendance_required\', \'hr.employee_verification_required\', \'hr.transfer_approval_required\', \'integration.encrypted_transport_required\', \'security.audit_logging_required\', \'security.idempotency_required\', \'security.scope_enforcement_required\', \'security.session_timeout_minutes\', \'workflow.distinct_actors_required\', \'workflow.prevent_self_approval\')\n           AND NEW.category_id\n               IS DISTINCT FROM OLD.category_id\n        THEN\n            RAISE EXCEPTION\n                \'Mandatory configuration cannot be reassigned\'\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n\n    IF NEW.is_security_critical = TRUE\n       AND NEW.key NOT IN (\'attendance.verification_required\', \'biometric.device_authentication_required\', \'finance.payment_reference_required\', \'finance.payroll_approval_required\', \'finance.verified_attendance_required\', \'hr.employee_verification_required\', \'hr.transfer_approval_required\', \'integration.encrypted_transport_required\', \'security.audit_logging_required\', \'security.idempotency_required\', \'security.scope_enforcement_required\', \'security.session_timeout_minutes\', \'workflow.distinct_actors_required\', \'workflow.prevent_self_approval\')\n    THEN\n        RAISE EXCEPTION\n            \'Unregistered critical configuration\'\n            USING ERRCODE = \'23514\';\n    END IF;\n\n    \n    IF NEW.key = \'attendance.verification_required\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'boolean\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'true\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'attendance\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    IF NEW.key = \'biometric.device_authentication_required\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'boolean\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'true\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'biometric\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    IF NEW.key = \'finance.payment_reference_required\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'boolean\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'true\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'finance\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    IF NEW.key = \'finance.payroll_approval_required\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'boolean\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'true\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'finance\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    IF NEW.key = \'finance.verified_attendance_required\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'boolean\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'true\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'finance\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    IF NEW.key = \'hr.employee_verification_required\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'boolean\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'true\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'hr\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    IF NEW.key = \'hr.transfer_approval_required\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'boolean\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'true\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'hr\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    IF NEW.key = \'integration.encrypted_transport_required\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'boolean\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'true\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'integration\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    IF NEW.key = \'security.audit_logging_required\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'boolean\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'true\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'security\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    IF NEW.key = \'security.idempotency_required\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'boolean\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'true\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'security\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    IF NEW.key = \'security.scope_enforcement_required\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'boolean\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'true\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'security\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    IF NEW.key = \'security.session_timeout_minutes\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'integer\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'30\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{"max": 120, "min": 5}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'security\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    IF NEW.key = \'workflow.distinct_actors_required\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'boolean\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'true\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'workflow\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    IF NEW.key = \'workflow.prevent_self_approval\' THEN\n\n        IF NEW.is_security_critical IS DISTINCT FROM TRUE\n           OR NEW.allow_organization_override\n                IS DISTINCT FROM FALSE\n           OR NEW.allow_branch_override\n                IS DISTINCT FROM FALSE\n           OR NEW.value_type\n                IS DISTINCT FROM \'boolean\'\n           OR NEW.default_value\n                IS DISTINCT FROM \'true\'::jsonb\n           OR NEW.validation_rules\n                IS DISTINCT FROM \'{}\'::jsonb\n           OR NEW.schema_version\n                IS DISTINCT FROM 1\n        THEN\n            RAISE EXCEPTION\n                \'Trusted configuration policy violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        PERFORM 1\n        FROM public.enterprise_configurationcategory\n        WHERE id = NEW.category_id\n          AND code = \'workflow\'\n          AND is_active = TRUE\n        FOR SHARE;\n\n        IF NOT FOUND THEN\n            RAISE EXCEPTION\n                \'Trusted configuration category violation: %\',\n                NEW.key\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n    \n\n    RETURN NEW;\n\nEND;\n$function$;\n\n\nCREATE FUNCTION public.secure360_guard_critical_category()\nRETURNS trigger\nLANGUAGE plpgsql\nSET search_path = pg_catalog, public\nAS $function$\nBEGIN\n\n    IF TG_OP = \'DELETE\' THEN\n\n        IF OLD.code IN (\'attendance\', \'biometric\', \'finance\', \'hr\', \'integration\', \'security\', \'workflow\') THEN\n            RAISE EXCEPTION\n                \'Protected configuration category cannot be deleted\'\n                USING ERRCODE = \'23514\';\n        END IF;\n\n        RETURN OLD;\n\n    END IF;\n\n    IF OLD.code IN (\'attendance\', \'biometric\', \'finance\', \'hr\', \'integration\', \'security\', \'workflow\') THEN\n\n        IF NEW.code IS DISTINCT FROM OLD.code\n           OR NEW.is_active IS DISTINCT FROM TRUE\n        THEN\n            RAISE EXCEPTION\n                \'Protected configuration category cannot be weakened\'\n                USING ERRCODE = \'23514\';\n        END IF;\n\n    END IF;\n\n    RETURN NEW;\n\nEND;\n$function$;\n\n\nCREATE FUNCTION public.secure360_guard_registry_truncate()\nRETURNS trigger\nLANGUAGE plpgsql\nSET search_path = pg_catalog, public\nAS $function$\nBEGIN\n\n    RAISE EXCEPTION\n        \'Protected configuration registry cannot be truncated\'\n        USING ERRCODE = \'23514\';\n\nEND;\n$function$;\n\n\nCREATE TRIGGER secure360_critical_definition_guard\nBEFORE INSERT OR UPDATE OR DELETE\nON public.enterprise_configurationdefinition\nFOR EACH ROW\nEXECUTE FUNCTION public.secure360_guard_critical_definition();\n\n\nCREATE TRIGGER secure360_critical_category_guard\nBEFORE UPDATE OR DELETE\nON public.enterprise_configurationcategory\nFOR EACH ROW\nEXECUTE FUNCTION public.secure360_guard_critical_category();\n\n\nCREATE TRIGGER secure360_definition_no_truncate\nBEFORE TRUNCATE\nON public.enterprise_configurationdefinition\nFOR EACH STATEMENT\nEXECUTE FUNCTION public.secure360_guard_registry_truncate();\n\n\nCREATE TRIGGER secure360_category_no_truncate\nBEFORE TRUNCATE\nON public.enterprise_configurationcategory\nFOR EACH STATEMENT\nEXECUTE FUNCTION public.secure360_guard_registry_truncate();\n\n\n-- Validate every existing definition through the new trigger.\n\nUPDATE public.enterprise_configurationdefinition\nSET key = key;\n\n\nDO $verification$\nBEGIN\n\n    IF (\n        SELECT COUNT(*)\n        FROM public.enterprise_configurationdefinition\n        WHERE key IN (\'attendance.verification_required\', \'biometric.device_authentication_required\', \'finance.payment_reference_required\', \'finance.payroll_approval_required\', \'finance.verified_attendance_required\', \'hr.employee_verification_required\', \'hr.transfer_approval_required\', \'integration.encrypted_transport_required\', \'security.audit_logging_required\', \'security.idempotency_required\', \'security.scope_enforcement_required\', \'security.session_timeout_minutes\', \'workflow.distinct_actors_required\', \'workflow.prevent_self_approval\')\n    ) <> 14 THEN\n\n        RAISE EXCEPTION\n            \'Mandatory configuration registry incomplete\'\n            USING ERRCODE = \'23514\';\n\n    END IF;\n\nEND;\n$verification$;\n\n'

REVERSE_SQL = '\n\nDROP TRIGGER secure360_category_no_truncate\nON public.enterprise_configurationcategory;\n\nDROP TRIGGER secure360_definition_no_truncate\nON public.enterprise_configurationdefinition;\n\nDROP TRIGGER secure360_critical_category_guard\nON public.enterprise_configurationcategory;\n\nDROP TRIGGER secure360_critical_definition_guard\nON public.enterprise_configurationdefinition;\n\nDROP FUNCTION public.secure360_guard_registry_truncate();\n\nDROP FUNCTION public.secure360_guard_critical_category();\n\nDROP FUNCTION public.secure360_guard_critical_definition();\n\n'




CATEGORY_REGISTRY = [{'code': 'attendance',
  'description': 'Attendance Management configuration registry.',
  'display_order': 3,
  'is_active': True,
  'name': 'Attendance Management'},
 {'code': 'automation',
  'description': 'Automation Management configuration registry.',
  'display_order': 9,
  'is_active': True,
  'name': 'Automation Management'},
 {'code': 'biometric',
  'description': 'Biometric Configuration configuration registry.',
  'display_order': 4,
  'is_active': True,
  'name': 'Biometric Configuration'},
 {'code': 'finance',
  'description': 'Finance and Payroll configuration registry.',
  'display_order': 7,
  'is_active': True,
  'name': 'Finance and Payroll'},
 {'code': 'fleet',
  'description': 'Fleet and Fuel Management configuration registry.',
  'display_order': 6,
  'is_active': True,
  'name': 'Fleet and Fuel Management'},
 {'code': 'guard_tour',
  'description': 'Guard Tour Configuration configuration registry.',
  'display_order': 5,
  'is_active': True,
  'name': 'Guard Tour Configuration'},
 {'code': 'hr',
  'description': 'Human Resources configuration registry.',
  'display_order': 2,
  'is_active': True,
  'name': 'Human Resources'},
 {'code': 'integration',
  'description': 'Integration and Offline Settings configuration registry.',
  'display_order': 11,
  'is_active': True,
  'name': 'Integration and Offline Settings'},
 {'code': 'organization',
  'description': 'Organizational Management configuration registry.',
  'display_order': 1,
  'is_active': True,
  'name': 'Organizational Management'},
 {'code': 'reporting',
  'description': 'Integrated Reporting configuration registry.',
  'display_order': 10,
  'is_active': True,
  'name': 'Integrated Reporting'},
 {'code': 'security',
  'description': 'System Security configuration registry.',
  'display_order': 12,
  'is_active': True,
  'name': 'System Security'},
 {'code': 'workflow',
  'description': 'Workflow Management configuration registry.',
  'display_order': 8,
  'is_active': True,
  'name': 'Workflow Management'}]

DEFINITION_REGISTRY = [{'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'attendance',
  'default_value': 'manual',
  'description': 'Attendance Capture Method. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'attendance.capture_method',
  'name': 'Attendance Capture Method',
  'schema_version': 1,
  'validation_rules': {'choices': ['manual',
                                   'biometric',
                                   'guard_tour',
                                   'mobile',
                                   'hybrid']},
  'value_type': 'choice'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'attendance',
  'default_value': 15,
  'description': 'Attendance Grace Period. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'attendance.grace_period_minutes',
  'name': 'Attendance Grace Period',
  'schema_version': 1,
  'validation_rules': {'max': 60, 'min': 0},
  'value_type': 'integer'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'attendance',
  'default_value': False,
  'description': 'Offline Attendance Capture. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'attendance.offline_capture_enabled',
  'name': 'Offline Attendance Capture',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'attendance',
  'default_value': True,
  'description': 'Attendance Verification Required. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'attendance.verification_required',
  'name': 'Attendance Verification Required',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'automation',
  'default_value': False,
  'description': 'Automatic Notifications Enabled. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'automation.automatic_notifications_enabled',
  'name': 'Automatic Notifications Enabled',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'automation',
  'default_value': False,
  'description': 'Background Jobs Enabled. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'automation.background_jobs_enabled',
  'name': 'Background Jobs Enabled',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'automation',
  'default_value': 'manual',
  'description': 'System Operating Mode. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'automation.operating_mode',
  'name': 'System Operating Mode',
  'schema_version': 1,
  'validation_rules': {'choices': ['manual', 'automated', 'hybrid']},
  'value_type': 'choice'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'automation',
  'default_value': 3,
  'description': 'Automation Retry Limit. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'automation.retry_limit',
  'name': 'Automation Retry Limit',
  'schema_version': 1,
  'validation_rules': {'max': 10, 'min': 0},
  'value_type': 'integer'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'biometric',
  'default_value': True,
  'description': 'Device Authentication Required. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'biometric.device_authentication_required',
  'name': 'Device Authentication Required',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'biometric',
  'default_value': False,
  'description': 'Biometric Integration Enabled. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'biometric.enabled',
  'name': 'Biometric Integration Enabled',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'biometric',
  'default_value': False,
  'description': 'Biometric Offline Capture. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'biometric.offline_capture_enabled',
  'name': 'Biometric Offline Capture',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'biometric',
  'default_value': 60,
  'description': 'Biometric Synchronization Interval. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'biometric.sync_interval_seconds',
  'name': 'Biometric Synchronization Interval',
  'schema_version': 1,
  'validation_rules': {'max': 3600, 'min': 15},
  'value_type': 'integer'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'finance',
  'default_value': True,
  'description': 'Payment Reference Required. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'finance.payment_reference_required',
  'name': 'Payment Reference Required',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'finance',
  'default_value': True,
  'description': 'Payroll Approval Required. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'finance.payroll_approval_required',
  'name': 'Payroll Approval Required',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'finance',
  'default_value': 'monthly',
  'description': 'Default Payroll Frequency. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'finance.payroll_frequency',
  'name': 'Default Payroll Frequency',
  'schema_version': 1,
  'validation_rules': {'choices': ['weekly', 'biweekly', 'monthly']},
  'value_type': 'choice'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'finance',
  'default_value': True,
  'description': 'Verified Attendance Required for Payroll. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'finance.verified_attendance_required',
  'name': 'Verified Attendance Required for Payroll',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'fleet',
  'default_value': 10,
  'description': 'Fuel Variance Alert Threshold. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'fleet.fuel_variance_percent',
  'name': 'Fuel Variance Alert Threshold',
  'schema_version': 1,
  'validation_rules': {'max': 100, 'min': 1},
  'value_type': 'integer'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'fleet',
  'default_value': 5000,
  'description': 'Maintenance Interval Kilometers. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'fleet.maintenance_interval_km',
  'name': 'Maintenance Interval Kilometers',
  'schema_version': 1,
  'validation_rules': {'max': 50000, 'min': 500},
  'value_type': 'integer'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'fleet',
  'default_value': 80,
  'description': 'Fleet Speed Alert Threshold. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'fleet.speed_alert_kph',
  'name': 'Fleet Speed Alert Threshold',
  'schema_version': 1,
  'validation_rules': {'max': 120, 'min': 10},
  'value_type': 'integer'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'fleet',
  'default_value': False,
  'description': 'Fleet Tracking Enabled. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'fleet.tracking_enabled',
  'name': 'Fleet Tracking Enabled',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'guard_tour',
  'default_value': 50,
  'description': 'Checkpoint Geofence Radius. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'guard_tour.checkpoint_radius_meters',
  'name': 'Checkpoint Geofence Radius',
  'schema_version': 1,
  'validation_rules': {'max': 500, 'min': 10},
  'value_type': 'integer'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'guard_tour',
  'default_value': False,
  'description': 'Guard Tour Integration Enabled. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'guard_tour.enabled',
  'name': 'Guard Tour Integration Enabled',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'guard_tour',
  'default_value': True,
  'description': 'Missed Patrol Alerts. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'guard_tour.missed_patrol_alert_enabled',
  'name': 'Missed Patrol Alerts',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'guard_tour',
  'default_value': 60,
  'description': 'Patrol Interval Minutes. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'guard_tour.patrol_interval_minutes',
  'name': 'Patrol Interval Minutes',
  'schema_version': 1,
  'validation_rules': {'max': 1440, 'min': 5},
  'value_type': 'integer'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'hr',
  'default_value': 30,
  'description': 'Document Expiry Alert Days. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'hr.document_expiry_alert_days',
  'name': 'Document Expiry Alert Days',
  'schema_version': 1,
  'validation_rules': {'max': 365, 'min': 1},
  'value_type': 'integer'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'hr',
  'default_value': True,
  'description': 'Employee Verification Required. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'hr.employee_verification_required',
  'name': 'Employee Verification Required',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'hr',
  'default_value': 90,
  'description': 'Probation Period Days. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'hr.probation_days',
  'name': 'Probation Period Days',
  'schema_version': 1,
  'validation_rules': {'max': 365, 'min': 0},
  'value_type': 'integer'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'hr',
  'default_value': True,
  'description': 'Employee Transfer Approval Required. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'hr.transfer_approval_required',
  'name': 'Employee Transfer Approval Required',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'integration',
  'default_value': 3,
  'description': 'API Retry Limit. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'integration.api_retry_limit',
  'name': 'API Retry Limit',
  'schema_version': 1,
  'validation_rules': {'max': 10, 'min': 0},
  'value_type': 'integer'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'integration',
  'default_value': 30,
  'description': 'API Timeout Seconds. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'integration.api_timeout_seconds',
  'name': 'API Timeout Seconds',
  'schema_version': 1,
  'validation_rules': {'max': 120, 'min': 5},
  'value_type': 'integer'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'integration',
  'default_value': True,
  'description': 'Encrypted Transport Required. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'integration.encrypted_transport_required',
  'name': 'Encrypted Transport Required',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'integration',
  'default_value': False,
  'description': 'Offline Synchronization Enabled. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'integration.offline_sync_enabled',
  'name': 'Offline Synchronization Enabled',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'organization',
  'default_value': 'UGX',
  'description': 'Default Currency. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'organization.currency',
  'name': 'Default Currency',
  'schema_version': 1,
  'validation_rules': {'choices': ['UGX', 'USD', 'KES', 'TZS', 'RWF']},
  'value_type': 'choice'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'organization',
  'default_value': 'DD/MM/YYYY',
  'description': 'Date Display Format. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'organization.date_format',
  'name': 'Date Display Format',
  'schema_version': 1,
  'validation_rules': {'choices': ['DD/MM/YYYY', 'YYYY-MM-DD']},
  'value_type': 'choice'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'organization',
  'default_value': 1,
  'description': 'Financial Year Start Month. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'organization.financial_year_start_month',
  'name': 'Financial Year Start Month',
  'schema_version': 1,
  'validation_rules': {'max': 12, 'min': 1},
  'value_type': 'integer'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'organization',
  'default_value': 'Africa/Kampala',
  'description': 'Organization Timezone. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'organization.timezone',
  'name': 'Organization Timezone',
  'schema_version': 1,
  'validation_rules': {'max_length': 100},
  'value_type': 'string'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'reporting',
  'default_value': False,
  'description': 'Consolidated Reports Enabled. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'reporting.consolidated_reports_enabled',
  'name': 'Consolidated Reports Enabled',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'reporting',
  'default_value': 'monthly',
  'description': 'Default Reporting Period. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'reporting.default_period',
  'name': 'Default Reporting Period',
  'schema_version': 1,
  'validation_rules': {'choices': ['daily',
                                   'weekly',
                                   'monthly',
                                   'quarterly',
                                   'annual']},
  'value_type': 'choice'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'reporting',
  'default_value': 'pdf',
  'description': 'Default Report Export Format. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'reporting.export_format',
  'name': 'Default Report Export Format',
  'schema_version': 1,
  'validation_rules': {'choices': ['pdf', 'xlsx', 'csv']},
  'value_type': 'choice'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'reporting',
  'default_value': True,
  'description': 'Include All Authorized Branches. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'reporting.include_all_branches',
  'name': 'Include All Authorized Branches',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'security',
  'default_value': True,
  'description': 'Audit Logging Required. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'security.audit_logging_required',
  'name': 'Audit Logging Required',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'security',
  'default_value': True,
  'description': 'Transactional Idempotency Required. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'security.idempotency_required',
  'name': 'Transactional Idempotency Required',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'security',
  'default_value': True,
  'description': 'Organizational Scope Enforcement Required. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'security.scope_enforcement_required',
  'name': 'Organizational Scope Enforcement Required',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'security',
  'default_value': 30,
  'description': 'Session Timeout Minutes. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'security.session_timeout_minutes',
  'name': 'Session Timeout Minutes',
  'schema_version': 1,
  'validation_rules': {'max': 120, 'min': 5},
  'value_type': 'integer'},
 {'allow_branch_override': True,
  'allow_organization_override': True,
  'category__code': 'workflow',
  'default_value': 48,
  'description': 'Default Approval Deadline. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'workflow.approval_deadline_hours',
  'name': 'Default Approval Deadline',
  'schema_version': 1,
  'validation_rules': {'max': 720, 'min': 1},
  'value_type': 'integer'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'workflow',
  'default_value': True,
  'description': 'Independent Workflow Actors Required. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'workflow.distinct_actors_required',
  'name': 'Independent Workflow Actors Required',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': True,
  'category__code': 'workflow',
  'default_value': False,
  'description': 'Workflow Escalation Enabled. Pending integration.',
  'is_active': False,
  'is_security_critical': False,
  'key': 'workflow.escalation_enabled',
  'name': 'Workflow Escalation Enabled',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'},
 {'allow_branch_override': False,
  'allow_organization_override': False,
  'category__code': 'workflow',
  'default_value': True,
  'description': 'Prevent Self Approval. Pending integration.',
  'is_active': False,
  'is_security_critical': True,
  'key': 'workflow.prevent_self_approval',
  'name': 'Prevent Self Approval',
  'schema_version': 1,
  'validation_rules': {},
  'value_type': 'boolean'}]


def initialize_configuration_registry(apps, schema_editor):

    connection = schema_editor.connection

    if connection.vendor != "postgresql":
        raise RuntimeError(
            "SECURE360 configuration protection requires PostgreSQL."
        )

    alias = connection.alias

    Category = apps.get_model(
        "enterprise", "ConfigurationCategory"
    )

    Definition = apps.get_model(
        "enterprise", "ConfigurationDefinition"
    )

    with connection.cursor() as cursor:

        cursor.execute("SET LOCAL lock_timeout = '5s'")

        cursor.execute("""
            LOCK TABLE
                public.enterprise_configurationcategory,
                public.enterprise_configurationdefinition
            IN SHARE ROW EXCLUSIVE MODE
        """)

    category_manager = Category.objects.using(alias)
    definition_manager = Definition.objects.using(alias)

    expected_codes = {
        row["code"] for row in CATEGORY_REGISTRY
    }

    expected_keys = {
        row["key"] for row in DEFINITION_REGISTRY
    }

    existing_codes = set(
        category_manager.values_list("code", flat=True)
    )

    existing_keys = set(
        definition_manager.values_list("key", flat=True)
    )

    if existing_codes - expected_codes:
        raise RuntimeError(
            "Unexpected configuration categories detected."
        )

    if existing_keys - expected_keys:
        raise RuntimeError(
            "Unexpected configuration definitions detected."
        )

    def identical(left, right):

        if type(left) is not type(right):
            return False

        if isinstance(left, dict):
            return (
                left.keys() == right.keys()
                and all(
                    identical(left[key], right[key])
                    for key in left
                )
            )

        if isinstance(left, list):
            return (
                len(left) == len(right)
                and all(
                    identical(a, b)
                    for a, b in zip(left, right)
                )
            )

        return left == right

    category_ids = {}

    for entry in CATEGORY_REGISTRY:

        values = dict(entry)
        code = values.pop("code")

        category, created = category_manager.get_or_create(
            code=code,
            defaults=values,
        )

        for field, expected in values.items():

            if not identical(
                getattr(category, field), expected
            ):
                raise RuntimeError(
                    f"Configuration category conflict: "
                    f"{code}.{field}"
                )

        category_ids[code] = category.pk

    for entry in DEFINITION_REGISTRY:

        values = dict(entry)

        key = values.pop("key")
        category_code = values.pop("category__code")

        values["category_id"] = category_ids[category_code]

        definition, created = (
            definition_manager.get_or_create(
                key=key,
                defaults=values,
            )
        )

        for field, expected in values.items():

            if not identical(
                getattr(definition, field), expected
            ):
                raise RuntimeError(
                    f"Configuration definition conflict: "
                    f"{key}.{field}"
                )

    if category_manager.count() != 12:
        raise RuntimeError(
            "Configuration category registry incomplete."
        )

    if definition_manager.count() != 48:
        raise RuntimeError(
            "Configuration definition registry incomplete."
        )

    if definition_manager.filter(
        is_security_critical=True
    ).count() != 14:
        raise RuntimeError(
            "Mandatory security registry incomplete."
        )

    if definition_manager.filter(is_active=True).exists():
        raise RuntimeError(
            "Unexpected active configuration definitions."
        )


class Migration(migrations.Migration):

    atomic = True

    dependencies = [
        (
            "enterprise",
            "0015_harden_configuration_constraints",
        ),
    ]

    operations = [
        migrations.RunPython(
            initialize_configuration_registry,
            reverse_code=migrations.RunPython.noop,
        ),
        migrations.RunSQL(
            sql=FORWARD_SQL,
            reverse_sql=REVERSE_SQL,
        ),
    ]
