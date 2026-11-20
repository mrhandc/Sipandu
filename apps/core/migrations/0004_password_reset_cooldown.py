from django.db import migrations


def create_password_reset_cooldown(apps, schema_editor):
    SystemConfig = apps.get_model('core', 'SystemConfig')
    SystemConfig.objects.get_or_create(
        key='PASSWORD_RESET_COOLDOWN_MINUTES',
        defaults={
            'value': '3',
            'deskripsi': 'Jeda minimal pengiriman OTP lupa password dalam menit.',
        },
    )


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0003_set_beru_address'),
    ]

    operations = [
        migrations.RunPython(create_password_reset_cooldown, migrations.RunPython.noop),
    ]
