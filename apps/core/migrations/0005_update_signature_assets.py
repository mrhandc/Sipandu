from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0004_password_reset_cooldown'),
    ]

    operations = [
        migrations.RenameField(
            model_name='suratbranding',
            old_name='qr_resmi',
            new_name='qr_ttd_pemerintah',
        ),
        migrations.AddField(
            model_name='suratbranding',
            name='stempel',
            field=models.ImageField(blank=True, null=True, upload_to='branding/', verbose_name='Stempel Resmi'),
        ),
        migrations.AlterField(
            model_name='suratbranding',
            name='qr_ttd_pemerintah',
            field=models.ImageField(blank=True, null=True, upload_to='branding/', verbose_name='QR Tanda Tangan Pemerintah'),
        ),
    ]
