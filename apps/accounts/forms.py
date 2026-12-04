import re
import secrets
from django import forms
from django.core.exceptions import ValidationError
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from apps.accounts.models import CustomUser, Wilayah, VerifikasiAkun


def validate_indonesia_phone(value):
    if not value:
        return
    cleaned = re.sub(r'[\s\-]', '', value)
    if not re.match(r'^(\+62|62|08)[0-9]{8,13}$', cleaned):
        raise ValidationError('Format nomor telepon tidak valid. Gunakan format Indonesia (misal: 08123456789 atau +628123456789).')


def validate_image_file(file):
    max_mb = 2
    if file.size > max_mb * 1024 * 1024:
        raise ValidationError(f'Ukuran file maksimal {max_mb}MB.')
    ext = file.name.split('.')[-1].lower()
    if ext not in ['jpg', 'jpeg', 'png']:
        raise ValidationError('Format foto harus JPG, JPEG, atau PNG.')


class WargaRegistrationForm(forms.ModelForm):
    email = forms.EmailField(
        required=True,
        widget=forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'nama@gmail.com'}),
        label='Email Gmail Aktif',
    )
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'placeholder': 'Minimal 6 karakter'}),
        label="Kata Sandi",
        min_length=6
    )
    password_confirm = forms.CharField(
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'placeholder': 'Ulangi kata sandi'}),
        label="Konfirmasi Kata Sandi"
    )
    foto_ktp = forms.ImageField(
        label="Foto KTP Asli",
        help_text="Pindai KTP menggunakan kamera perangkat (Maks. 2MB)",
        widget=forms.FileInput(attrs={'class': 'd-none', 'accept': 'image/*', 'data-camera-input': 'ktp'}),
        validators=[validate_image_file]
    )
    foto_wajah = forms.ImageField(
        label="Foto Wajah / Pas Foto (Selfie)",
        help_text="Ambil foto wajah untuk proses face recognition (Maks. 2MB)",
        widget=forms.FileInput(attrs={'class': 'd-none', 'accept': 'image/*', 'data-camera-input': 'wajah'}),
        validators=[validate_image_file]
    )

    class Meta:
        model = CustomUser
        fields = ['first_name', 'nik', 'email', 'no_hp', 'wilayah', 'alamat']
        widgets = {
            'first_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nama lengkap sesuai KTP'}),
            'nik': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '16 digit NIK', 'maxlength': '16'}),
            'email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'nama@email.com'}),
            'no_hp': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '08xxxxxxxxxx'}),
            'wilayah': forms.Select(attrs={'class': 'form-select'}),
            'alamat': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Alamat jalan, nomor rumah, gang'}),
        }
        labels = {
            'first_name': 'Nama Lengkap Sesuai KTP',
            'nik': 'Nomor Induk Kependudukan (NIK)',
        }

    def clean_nik(self):
        nik = self.cleaned_data.get('nik', '').strip()
        if not re.match(r'^\d{16}$', nik):
            raise ValidationError('NIK wajib terdiri dari tepat 16 digit angka (§5.1).')
        if CustomUser.objects.filter(nik=nik).exists():
            raise ValidationError('NIK ini sudah terdaftar dalam sistem.')
        return nik

    def clean_email(self):
        email = self.cleaned_data.get('email', '').strip().lower()
        if CustomUser.objects.filter(email__iexact=email).exists():
            raise ValidationError('Email ini sudah digunakan oleh akun lain.')
        return email

    def clean_first_name(self):
        nama = self.cleaned_data.get('first_name', '').strip()
        if not nama:
            raise ValidationError('Nama lengkap wajib diisi.')
        if not re.match(r'^[A-Za-z\s\.,\'\-\`]+$', nama):
            raise ValidationError('Nama hanya boleh mengandung huruf, spasi, dan tanda baca umum.')
        return nama

    def clean_alamat(self):
        alamat = self.cleaned_data.get('alamat', '').strip()
        if len(alamat) < 5:
            raise ValidationError('Alamat domisili minimal 5 karakter.')
        return alamat

    def clean_no_hp(self):
        no_hp = self.cleaned_data.get('no_hp', '').strip()
        validate_indonesia_phone(no_hp)
        return no_hp

    def clean(self):
        cleaned_data = super().clean()
        p1 = cleaned_data.get('password')
        p2 = cleaned_data.get('password_confirm')
        if p1 and p2 and p1 != p2:
            self.add_error('password_confirm', 'Konfirmasi kata sandi tidak cocok.')
        return cleaned_data


class AdminVerifyAkunForm(forms.Form):
    status = forms.ChoiceField(
        choices=[
            (CustomUser.StatusAkun.AKTIF, 'Setujui & Aktifkan Akun (AKTIF)'),
            (CustomUser.StatusAkun.DITOLAK, 'Tolak Verifikasi (DITOLAK)'),
        ],
        widget=forms.RadioSelect(attrs={'class': 'form-check-input'})
    )
    catatan = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Wajib diisi jika menolak pendaftaran'}),
        label="Catatan / Alasan"
    )

    def clean(self):
        cleaned_data = super().clean()
        status = cleaned_data.get('status')
        catatan = cleaned_data.get('catatan', '').strip()
        if status == CustomUser.StatusAkun.DITOLAK and not catatan:
            self.add_error('catatan', 'Catatan alasan wajib diisi saat menolak verifikasi (§10.1).')
        return cleaned_data


class UsernameOrEmailAuthenticationForm(AuthenticationForm):
    username = forms.CharField(
        label='Email Gmail atau Kode Pengguna',
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'nama@gmail.com atau kode pengguna', 'autofocus': True}),
    )

    def clean(self):
        identifier = self.cleaned_data.get('username', '').strip()
        password = self.cleaned_data.get('password')
        if identifier and password:
            user = authenticate(self.request, username=identifier, password=password)
            if user is None and '@' in identifier:
                candidate = CustomUser.objects.filter(email__iexact=identifier).first()
                if candidate:
                    user = authenticate(self.request, username=candidate.username, password=password)
            if user is None:
                raise forms.ValidationError('Email/kode pengguna atau kata sandi tidak sesuai.')
            self.confirm_login_allowed(user)
            self.user_cache = user
        return self.cleaned_data


class UserContactForm(forms.ModelForm):
    email = forms.EmailField(required=True, label='Email Gmail')

    class Meta:
        model = CustomUser
        fields = ['email', 'no_hp']
        widgets = {
            'email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'nama@gmail.com'}),
            'no_hp': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '08xxxxxxxxxx'}),
        }

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if CustomUser.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise ValidationError('Email ini sudah digunakan oleh akun lain.')
        return email

    def clean_no_hp(self):
        value = self.cleaned_data.get('no_hp', '').strip()
        validate_indonesia_phone(value)
        return value


class AdminUserUpdateForm(forms.ModelForm):
    new_password = forms.CharField(required=False, min_length=6, widget=forms.PasswordInput(attrs={'class': 'form-control'}), label='Kata sandi baru (opsional)')

    class Meta:
        model = CustomUser
        fields = ['first_name', 'last_name', 'email', 'no_hp', 'nik', 'wilayah', 'alamat', 'role', 'status_akun', 'is_active']
        widgets = {
            'first_name': forms.TextInput(attrs={'class': 'form-control'}),
            'last_name': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'no_hp': forms.TextInput(attrs={'class': 'form-control'}),
            'nik': forms.TextInput(attrs={'class': 'form-control', 'maxlength': '16'}),
            'wilayah': forms.Select(attrs={'class': 'form-select'}),
            'alamat': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'role': forms.Select(attrs={'class': 'form-select'}),
            'status_akun': forms.Select(attrs={'class': 'form-select'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def clean_email(self):
        email = self.cleaned_data.get('email', '').strip().lower()
        if email and CustomUser.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise ValidationError('Email ini sudah digunakan oleh akun lain.')
        return email

    def clean_no_hp(self):
        value = self.cleaned_data.get('no_hp', '').strip()
        validate_indonesia_phone(value)
        return value

    def clean_nik(self):
        nik = self.cleaned_data.get('nik', '').strip()
        if nik and not re.match(r'^\d{16}$', nik):
            raise ValidationError('NIK harus kosong atau tepat 16 digit.')
        if nik and CustomUser.objects.filter(nik=nik).exclude(pk=self.instance.pk).exists():
            raise ValidationError('NIK ini sudah digunakan akun lain.')
        return nik or None


class PasswordResetRequestForm(forms.Form):
    no_hp = forms.CharField(label='Nomor WhatsApp terdaftar', widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': '08xxxxxxxxxx'}))

    def clean_no_hp(self):
        value = self.cleaned_data['no_hp'].strip()
        validate_indonesia_phone(value)
        return value


class PasswordResetConfirmForm(forms.Form):
    no_hp = forms.CharField(label='Nomor WhatsApp terdaftar', widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': '08xxxxxxxxxx'}))
    otp = forms.CharField(label='Kode OTP WhatsApp', min_length=6, max_length=6, widget=forms.TextInput(attrs={'class': 'form-control', 'inputmode': 'numeric', 'placeholder': '6 digit kode'}))
    password = forms.CharField(label='Kata sandi baru', min_length=6, widget=forms.PasswordInput(attrs={'class': 'form-control'}))
    password_confirm = forms.CharField(label='Ulangi kata sandi baru', widget=forms.PasswordInput(attrs={'class': 'form-control'}))

    def clean_no_hp(self):
        value = self.cleaned_data['no_hp'].strip()
        validate_indonesia_phone(value)
        return value

    def clean_otp(self):
        value = self.cleaned_data['otp'].strip()
        if not value.isdigit():
            raise ValidationError('OTP harus berupa 6 digit angka.')
        return value

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('password') and cleaned.get('password_confirm') and cleaned['password'] != cleaned['password_confirm']:
            self.add_error('password_confirm', 'Konfirmasi kata sandi tidak cocok.')
        if cleaned.get('password'):
            try:
                validate_password(cleaned['password'])
            except ValidationError as exc:
                self.add_error('password', exc)
        return cleaned


class PasswordResetForm(forms.Form):
    """Satu form untuk meminta OTP dan mengganti kata sandi."""

    no_hp = forms.CharField(
        label='Nomor WhatsApp terdaftar',
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': '08xxxxxxxxxx', 'autocomplete': 'tel'})
    )
    otp = forms.CharField(
        label='Kode OTP WhatsApp',
        required=False,
        min_length=6,
        max_length=6,
        widget=forms.TextInput(attrs={'class': 'form-control', 'inputmode': 'numeric', 'placeholder': '6 digit kode', 'autocomplete': 'one-time-code'})
    )
    password = forms.CharField(
        label='Kata sandi baru',
        required=False,
        min_length=6,
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'autocomplete': 'new-password'})
    )
    password_confirm = forms.CharField(
        label='Ulangi kata sandi baru',
        required=False,
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'autocomplete': 'new-password'})
    )

    def clean_no_hp(self):
        value = self.cleaned_data.get('no_hp', '').strip()
        if value:
            validate_indonesia_phone(value)
        return value

    def clean_otp(self):
        value = self.cleaned_data.get('otp', '').strip()
        if value and (not value.isdigit() or len(value) != 6):
            raise ValidationError('OTP harus berupa 6 digit angka.')
        return value

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('password') and cleaned.get('password_confirm') and cleaned['password'] != cleaned['password_confirm']:
            self.add_error('password_confirm', 'Konfirmasi kata sandi tidak cocok.')
        if cleaned.get('password'):
            try:
                validate_password(cleaned['password'])
            except ValidationError as exc:
                self.add_error('password', exc)
        return cleaned

    def validate_request(self):
        self.is_valid()
        if not self.cleaned_data.get('no_hp'):
            self.add_error('no_hp', 'Nomor WhatsApp wajib diisi.')
        return not self.errors

    def validate_confirmation(self):
        self.is_valid()
        required = {
            'no_hp': 'Nomor WhatsApp wajib diisi.',
            'otp': 'Kode OTP wajib diisi.',
            'password': 'Kata sandi baru wajib diisi.',
            'password_confirm': 'Konfirmasi kata sandi wajib diisi.',
        }
        for name, message in required.items():
            if not self.cleaned_data.get(name):
                self.add_error(name, message)
        return not self.errors


class PasswordResetPhoneForm(forms.Form):
    """Langkah 1: hanya meminta nomor WhatsApp."""

    no_hp = forms.CharField(
        label='Nomor WhatsApp terdaftar',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': '08xxxxxxxxxx',
            'autocomplete': 'tel',
            'inputmode': 'tel',
        }),
    )

    def clean_no_hp(self):
        value = self.cleaned_data['no_hp'].strip()
        validate_indonesia_phone(value)
        return value


class PasswordResetOtpForm(forms.Form):
    """Langkah 2: validasi OTP tanpa meminta nomor HP lagi."""

    otp = forms.CharField(
        label='Kode OTP WhatsApp',
        min_length=6,
        max_length=6,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'inputmode': 'numeric',
            'autocomplete': 'one-time-code',
            'placeholder': '6 digit kode',
        }),
    )

    def clean_otp(self):
        value = self.cleaned_data['otp'].strip()
        if not value.isdigit() or len(value) != 6:
            raise ValidationError('OTP harus berupa 6 digit angka.')
        return value


class PasswordResetNewPasswordForm(forms.Form):
    """Langkah 3: membuat kata sandi baru setelah OTP valid."""

    password = forms.CharField(
        label='Kata sandi baru',
        min_length=6,
        widget=forms.PasswordInput(attrs={
            'class': 'form-control',
            'autocomplete': 'new-password',
        }),
    )
    password_confirm = forms.CharField(
        label='Ulangi kata sandi baru',
        widget=forms.PasswordInput(attrs={
            'class': 'form-control',
            'autocomplete': 'new-password',
        }),
    )

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('password') and cleaned.get('password_confirm') and cleaned['password'] != cleaned['password_confirm']:
            self.add_error('password_confirm', 'Konfirmasi kata sandi tidak cocok.')
        if cleaned.get('password'):
            try:
                validate_password(cleaned['password'])
            except ValidationError as exc:
                self.add_error('password', exc)
        return cleaned
