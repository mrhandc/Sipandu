import re

from django import forms
from django.forms import inlineformset_factory

from apps.surat.models import JenisSurat, FormFieldSurat
from apps.pengajuan.models import Persyaratan


class JenisSuratForm(forms.ModelForm):
    class Meta:
        model = JenisSurat
        fields = ['kode', 'nama', 'deskripsi', 'masa_berlaku_hari', 'is_active']
        widgets = {
            'kode': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Contoh: SKTM'}),
            'nama': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Surat Keterangan Tidak Mampu'}),
            'deskripsi': forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'Jelaskan kegunaan surat untuk membantu warga memilih layanan.'}),
            'masa_berlaku_hari': forms.NumberInput(attrs={'class': 'form-control', 'min': '1'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def clean_kode(self):
        return self.cleaned_data['kode'].strip().upper()


class FormFieldSuratForm(forms.ModelForm):
    class Meta:
        model = FormFieldSurat
        fields = ['kode', 'label', 'tipe', 'petunjuk', 'pilihan', 'wajib', 'urutan']
        widgets = {
            'kode': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'nama_ayah'}),
            'label': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nama Ayah Kandung'}),
            'tipe': forms.Select(attrs={'class': 'form-select'}),
            'petunjuk': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Contoh: tulis sesuai Kartu Keluarga'}),
            'pilihan': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Pilihan 1\nPilihan 2'}),
            'wajib': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'urutan': forms.NumberInput(attrs={'class': 'form-control', 'min': '1'}),
        }

    def clean_kode(self):
        kode = self.cleaned_data['kode'].strip().lower()
        if not re.fullmatch(r'[a-z][a-z0-9_]*', kode):
            raise forms.ValidationError('Kode hanya boleh berisi huruf kecil, angka, dan garis bawah; harus diawali huruf.')
        return kode

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('tipe') == FormFieldSurat.FieldType.SELECT and not cleaned.get('pilihan', '').strip():
            self.add_error('pilihan', 'Isi minimal satu pilihan untuk tipe Pilihan.')
        if cleaned.get('tipe') != FormFieldSurat.FieldType.SELECT:
            cleaned['pilihan'] = ''
        return cleaned


class PersyaratanSuratForm(forms.ModelForm):
    class Meta:
        model = Persyaratan
        fields = ['nama_dokumen', 'keterangan', 'is_required']
        widgets = {
            'nama_dokumen': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Contoh: Kartu Keluarga'}),
            'keterangan': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Format PDF/JPG, maksimal 2 MB'}),
            'is_required': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }


FormFieldSuratFormSet = inlineformset_factory(
    JenisSurat,
    FormFieldSurat,
    form=FormFieldSuratForm,
    extra=1,
    can_delete=True,
)

PersyaratanSuratFormSet = inlineformset_factory(
    JenisSurat,
    Persyaratan,
    form=PersyaratanSuratForm,
    extra=1,
    can_delete=True,
)
