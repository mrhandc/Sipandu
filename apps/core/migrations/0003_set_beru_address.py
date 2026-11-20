from django.db import migrations


def set_beru_address(apps, schema_editor):
    SystemConfig = apps.get_model('core', 'SystemConfig')
    Wilayah = apps.get_model('accounts', 'Wilayah')
    values = {
        'NAMA_DESA': 'Desa Beru',
        'KECAMATAN': 'Kecamatan Sarirejo',
        'KABUPATEN': 'Kabupaten Lamongan',
        'PROVINSI': 'Jawa Timur',
        'ALAMAT_KANTOR': 'Desa Beru, Kec. Sarirejo, Kabupaten Lamongan, Jawa Timur',
    }
    for key, value in values.items():
        config, _ = SystemConfig.objects.get_or_create(key=key, defaults={'value': value, 'deskripsi': 'Alamat kantor Desa Beru'})
        if config.value in {'Desa Sukamaju', 'Kecamatan Wonosari', 'Kabupaten Malang', 'Jawa Timur'} or key == 'ALAMAT_KANTOR':
            config.value = value
            config.save(update_fields=['value', 'updated_at'])

    Wilayah.objects.filter(nama_desa='Desa Sukamaju').update(nama_desa='Desa Beru')
    Wilayah.objects.filter(kecamatan='Kecamatan Wonosari').update(kecamatan='Kecamatan Sarirejo')
    Wilayah.objects.filter(kabupaten='Kabupaten Malang').update(kabupaten='Kabupaten Lamongan')


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0002_suratbranding'),
        ('accounts', '0002_alter_wilayah_kabupaten_alter_wilayah_kecamatan_and_more'),
    ]
    operations = [migrations.RunPython(set_beru_address, migrations.RunPython.noop)]
