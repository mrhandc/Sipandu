from django.db import migrations


def create_pdf_ttl_config(apps, schema_editor):
    SystemConfig = apps.get_model('core', 'SystemConfig')
    SystemConfig.objects.get_or_create(
        key='SURAT_PDF_TEMP_TTL_SECONDS',
        defaults={
            'value': '300',
            'deskripsi': 'Lama file PDF surat sementara tersedia setelah dibuka (detik).',
        },
    )


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0005_update_signature_assets'),
    ]

    operations = [
        migrations.RunPython(create_pdf_ttl_config, migrations.RunPython.noop),
    ]
