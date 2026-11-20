from django import forms
from apps.core.models import SuratBranding


class SuratBrandingForm(forms.ModelForm):
    class Meta:
        model = SuratBranding
        fields = ['nama_kepala_desa', 'nip_kepala_desa', 'alamat_kantor', 'logo_kiri', 'logo_kanan', 'ttd_kades', 'stempel', 'qr_ttd_pemerintah']
        widgets = {
            'nama_kepala_desa': forms.TextInput(attrs={'class': 'form-control'}),
            'nip_kepala_desa': forms.TextInput(attrs={'class': 'form-control'}),
            'alamat_kantor': forms.TextInput(attrs={'class': 'form-control'}),
            'logo_kiri': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
            'logo_kanan': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
            'ttd_kades': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
            'stempel': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
            'qr_ttd_pemerintah': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
        }
