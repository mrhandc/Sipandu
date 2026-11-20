from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone
from apps.pengajuan.models import Pengajuan, DokumenPengajuan, Persyaratan
from apps.surat.models import JenisSurat, Surat, FormFieldSurat
from apps.accounts.forms import validate_image_file


def validate_doc_file(file):
    max_mb = 2
    if file.size > max_mb * 1024 * 1024:
        raise ValidationError(f'Ukuran file lampiran maksimal {max_mb}MB (§5.1).')
    ext = file.name.split('.')[-1].lower()
    if ext not in ['pdf', 'jpg', 'jpeg', 'png']:
        raise ValidationError('Format file yang diperbolehkan hanya PDF, JPG, JPEG, atau PNG.')


class PengajuanCreateForm(forms.ModelForm):
    # Field opsional sesuai jenis surat
    nama_usaha = forms.CharField(required=False, widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nama Usaha / Toko (Khusus SKU)'}))
    jenis_usaha = forms.CharField(required=False, widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Bidang Usaha misal: Kuliner, Perdagangan'}))
    penghasilan_bulanan = forms.CharField(required=False, widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Estimasi Penghasilan per Bulan (Khusus SKTM)'}))
    tanggungan = forms.CharField(required=False, widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Jumlah Anggota Keluarga Tanggungan'}))

    class Meta:
        model = Pengajuan
        fields = ['jenis_surat', 'keperluan']
        widgets = {
            'jenis_surat': forms.Select(attrs={'class': 'form-select', 'id': 'select-jenis-surat'}),
            'keperluan': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Jelaskan tujuan dan keperluan pengajuan surat keterangan ini'}),
        }

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        self.fields['jenis_surat'].queryset = JenisSurat.objects.filter(is_active=True)
        self.dynamic_fields = []

        # Semua field aktif dirender di halaman, lalu JavaScript hanya
        # menampilkan field sesuai jenis surat yang dipilih. Dengan cara ini
        # pilihan jenis surat dapat diganti tanpa memuat ulang halaman.
        definitions = list(
            FormFieldSurat.objects.filter(jenis_surat__is_active=True)
            .select_related('jenis_surat')
            .order_by('jenis_surat__nama', 'urutan', 'id')
        )
        for definition in definitions:
            field_name = f'data_field_{definition.pk}'
            field = self._build_dynamic_field(definition)
            self.fields[field_name] = field
            self.dynamic_fields.append({
                'definition': definition,
                'name': field_name,
                'field': self[field_name],
            })

    @staticmethod
    def _build_dynamic_field(definition):
        common = {'required': False, 'label': definition.label, 'help_text': definition.petunjuk}
        if definition.tipe == FormFieldSurat.FieldType.TEXTAREA:
            return forms.CharField(widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 3}), **common)
        if definition.tipe == FormFieldSurat.FieldType.NUMBER:
            return forms.CharField(widget=forms.NumberInput(attrs={'class': 'form-control'}), **common)
        if definition.tipe == FormFieldSurat.FieldType.DATE:
            return forms.DateField(widget=forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}), **common)
        if definition.tipe == FormFieldSurat.FieldType.SELECT:
            choices = [('', 'Pilih salah satu')] + [(option, option) for option in definition.pilihan_list()]
            return forms.ChoiceField(choices=choices, widget=forms.Select(attrs={'class': 'form-select'}), **common)
        if definition.tipe == FormFieldSurat.FieldType.CHECKBOX:
            return forms.BooleanField(widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}), **common)
        return forms.CharField(widget=forms.TextInput(attrs={'class': 'form-control'}), **common)

    @property
    def dynamic_groups(self):
        groups = []
        group_by_id = {}
        for item in self.dynamic_fields:
            jenis = item['definition'].jenis_surat
            group = group_by_id.get(jenis.pk)
            if group is None:
                group = {'jenis': jenis, 'fields': []}
                group_by_id[jenis.pk] = group
                groups.append(group)
            group['fields'].append(item)
        return groups

    def clean(self):
        cleaned_data = super().clean()
        jenis_surat = cleaned_data.get('jenis_surat')

        if jenis_surat and self.user:
            # Aturan Bisnis §15.2: Periksa surat sejenis yang masih AKTIF
            surat_aktif = Surat.objects.filter(
                warga=self.user,
                jenis_surat=jenis_surat,
                status_surat=Surat.StatusSurat.AKTIF,
                tanggal_kadaluarsa__gte=timezone.now().date()
            ).first()

            if surat_aktif:
                raise ValidationError(
                    f"Anda masih memiliki {jenis_surat.nama} yang masih berlaku "
                    f"(Nomor: {surat_aktif.nomor_surat}, Berlaku sampai: {surat_aktif.tanggal_kadaluarsa.strftime('%d-%m-%Y')}). "
                    f"Pengajuan surat sejenis tidak diizinkan selama surat sebelumnya masih aktif (§15.2)."
                )

        if jenis_surat:
            for item in self.dynamic_fields:
                definition = item['definition']
                if definition.jenis_surat_id != jenis_surat.pk:
                    continue
                field_name = item['name']
                value = cleaned_data.get(field_name)
                if definition.wajib and (value is None or value is False or str(value).strip() == ''):
                    self.add_error(field_name, f'{definition.label} wajib diisi.')
                elif hasattr(value, 'isoformat'):
                    cleaned_data[field_name] = value.isoformat()

        return cleaned_data


class PengajuanRevisiForm(forms.ModelForm):
    class Meta:
        model = Pengajuan
        fields = ['keperluan']
        widgets = {
            'keperluan': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
        }
