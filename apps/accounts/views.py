import logging
import math
import secrets
from datetime import timedelta

from django.conf import settings
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import login, logout, authenticate
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.utils import timezone
from apps.accounts.models import CustomUser, PasswordResetRequest, VerifikasiAkun, Wilayah
from apps.accounts.forms import (
    AdminUserUpdateForm,
    AdminVerifyAkunForm,
    PasswordResetForm,
    PasswordResetPhoneForm,
    PasswordResetOtpForm,
    PasswordResetNewPasswordForm,
    UserContactForm,
    UsernameOrEmailAuthenticationForm,
    WargaRegistrationForm,
)
from apps.accounts.decorators import admin_required
from apps.core.models import AuditLog, Notifikasi, SystemConfig
from apps.core.services.whatsapp import (
    normalize_phone_number,
    send_whatsapp_to_user,
    send_whatsapp_to_role,
)
from apps.accounts.services.ocr import (
    OCRBusy,
    OCRTimeout,
    extract_ktp_fields,
    ocr_status,
)
from apps.core.services.whatsapp import normalize_phone_number

logger = logging.getLogger(__name__)


def login_view(request):
    if request.user.is_authenticated:
        return redirect('core:dashboard')

    if request.method == 'POST':
        form = UsernameOrEmailAuthenticationForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            login(request, user)
            messages.success(request, f"Selamat datang kembali, {user.get_full_name() or user.username}!")
            
            # Cek status akun warga (§10.2)
            if user.is_warga and user.status_akun != CustomUser.StatusAkun.AKTIF:
                return redirect('accounts:status_akun')
            return redirect('core:dashboard')
        else:
            messages.error(request, "Nama pengguna atau kata sandi tidak valid.")
    else:
        form = UsernameOrEmailAuthenticationForm(request)

    return render(request, 'accounts/login.html', {'form': form})


def logout_view(request):
    logout(request)
    messages.info(request, "Anda telah berhasil keluar dari sistem.")
    return redirect('accounts:login')


def register_warga_view(request):
    if request.user.is_authenticated:
        return redirect('core:dashboard')

    if request.method == 'POST':
        form = WargaRegistrationForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                with transaction.atomic():
                    user = form.save(commit=False)
                    user.username = _new_user_code()
                    user.role = CustomUser.Role.WARGA
                    user.status_akun = CustomUser.StatusAkun.PENDING_VERIFIKASI
                    user.set_password(form.cleaned_data['password'])
                    user.save()

                    # Simpan Verifikasi Identitas (§10.1)
                    VerifikasiAkun.objects.create(
                        user=user,
                        foto_ktp=form.cleaned_data['foto_ktp'],
                        foto_wajah=form.cleaned_data['foto_wajah'],
                        status=CustomUser.StatusAkun.PENDING_VERIFIKASI
                    )

                    # Audit Log
                    AuditLog.objects.create(
                        actor=user,
                        action="REGISTRASI_WARGA",
                        module="accounts",
                        details=f"Pendaftaran akun warga NIK: {user.nik}",
                        ip_address=request.META.get('REMOTE_ADDR', '')
                    )
            except IntegrityError:
                # Menangani race condition ketika NIK didaftarkan tepat bersamaan
                # oleh request lain setelah clean_nik() selesai dijalankan.
                form.add_error('nik', 'NIK ini sudah terdaftar dalam sistem. Silakan gunakan NIK lain.')
            else:
                # Notifikasi hanya dikirim setelah transaksi database benar-benar commit.
                transaction.on_commit(lambda: send_whatsapp_to_role(
                    CustomUser.Role.ADMIN,
                    (
                        f"🔔 *PENDAFTARAN WARGA BARU SIPANDU*\n\n"
                        f"Nama: *{user.get_full_name() or user.username}*\n"
                        f"NIK: {user.masked_nik}\n"
                        f"Wilayah: {user.wilayah or '-'}\n\n"
                        f"Silakan lakukan verifikasi hasil scan KTP dan face recognition melalui menu Admin Desa."
                    )
                ))

                login(request, user)
                messages.success(
                    request,
                    "Pendaftaran berhasil! Hasil scan KTP dan face recognition Anda sedang menunggu verifikasi Admin Desa."
                )
                return redirect('accounts:status_akun')
    else:
        form = WargaRegistrationForm()

    return render(request, 'accounts/register.html', {'form': form})


def _new_user_code():
    """Internal unique code; warga no longer needs to invent a username."""
    while True:
        code = f'WARGA-{secrets.token_hex(5).upper()}'
        if not CustomUser.objects.filter(username=code).exists():
            return code


@login_required
def profile_view(request):
    if request.method == 'POST':
        form = UserContactForm(request.POST, instance=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, 'Email dan nomor WhatsApp berhasil diperbarui.')
            return redirect('accounts:profile')
    else:
        form = UserContactForm(instance=request.user)
    return render(request, 'accounts/profile.html', {'form': form})


def _phone_candidates(value):
    normalized = normalize_phone_number(value)
    candidates = {value.strip(), normalized}
    if normalized.startswith('62'):
        candidates.add('0' + normalized[2:])
    return [candidate for candidate in candidates if candidate]


PASSWORD_RESET_STEP = 'password_reset_step'
PASSWORD_RESET_REQUEST_ID = 'password_reset_request_id'
PASSWORD_RESET_VERIFIED_ID = 'password_reset_verified_id'
PASSWORD_RESET_PHONE_KEY = 'password_reset_phone_key'


def _clear_password_reset_step(request):
    # Cooldown key sengaja dipertahankan agar halaman "Ganti nomor" tetap
    # menampilkan timer untuk nomor yang sama.
    for key in (PASSWORD_RESET_STEP, PASSWORD_RESET_REQUEST_ID, PASSWORD_RESET_VERIFIED_ID):
        request.session.pop(key, None)
    request.session.modified = True


def _password_reset_phone_key(phone, user=None):
    if user:
        return f'user:{user.pk}'
    return f'phone:{normalize_phone_number(phone)}'


def _session_cooldown_remaining(request, phone_key, cooldown_minutes):
    if not cooldown_minutes:
        return 0
    last_key = request.session.get(PASSWORD_RESET_PHONE_KEY)
    last_sent_at = request.session.get('password_reset_last_sent_at')
    if not last_sent_at or (phone_key and last_key != phone_key):
        return 0
    return max(0, math.ceil(float(last_sent_at) + cooldown_minutes * 60 - timezone.now().timestamp()))


def _reset_context(cooldown_minutes, step, form, cooldown_remaining=0, otp_remaining=0):
    return {
        'form': form,
        'step': step,
        'cooldown_minutes': cooldown_minutes,
        'cooldown_remaining': max(0, cooldown_remaining),
        'otp_remaining': max(0, otp_remaining),
    }


def _render_password_reset_phone(request, cooldown_minutes, form=None, cooldown_remaining=0):
    return render(request, 'accounts/password_reset.html', _reset_context(
        cooldown_minutes,
        'phone',
        form or PasswordResetPhoneForm(),
        cooldown_remaining=cooldown_remaining,
    ))


def _legacy_password_reset_confirmation(request):
    """Kompatibilitas untuk POST lama; UI baru tidak menampilkan form gabungan."""
    form = PasswordResetForm(request.POST)
    if not form.validate_confirmation():
        return form, None
    user = CustomUser.objects.filter(
        no_hp__in=_phone_candidates(form.cleaned_data['no_hp']),
        is_active=True,
    ).first()
    reset = PasswordResetRequest.objects.filter(user=user, used_at__isnull=True).first() if user else None
    if not reset or not reset.is_valid or not check_password(form.cleaned_data['otp'], reset.otp_hash):
        if reset:
            reset.attempts += 1
            reset.save(update_fields=['attempts'])
        form.add_error('otp', 'OTP salah atau sudah kedaluwarsa.')
        return form, None
    return form, reset


def password_reset_view(request):
    """Wizard lupa password: nomor HP -> OTP -> password baru."""
    cooldown_minutes = max(0, SystemConfig.get_int('PASSWORD_RESET_COOLDOWN_MINUTES', 3))

    if request.method == 'GET' and request.GET.get('ganti_nomor') == '1':
        _clear_password_reset_step(request)
        return redirect('accounts:password_reset')

    step = request.session.get(PASSWORD_RESET_STEP, 'phone')
    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'request_otp':
            form = PasswordResetPhoneForm(request.POST)
            if form.is_valid():
                phone = form.cleaned_data['no_hp']
                now = timezone.now()
                user = CustomUser.objects.filter(
                    no_hp__in=_phone_candidates(phone),
                    is_active=True,
                ).first()
                phone_key = _password_reset_phone_key(phone, user)
                remaining = _session_cooldown_remaining(request, phone_key, cooldown_minutes)

                if user and cooldown_minutes:
                    last_reset = PasswordResetRequest.objects.filter(user=user).order_by('-created_at').first()
                    if last_reset:
                        remaining = max(
                            remaining,
                            max(0, math.ceil(last_reset.created_at.timestamp() + cooldown_minutes * 60 - now.timestamp())),
                        )

                if remaining:
                    messages.warning(request, 'Permintaan OTP ditahan sementara. Nomor ini sedang dilindungi sampai timer selesai.')
                    return _render_password_reset_phone(request, cooldown_minutes, form, remaining)

                # Simpan timer untuk nomor yang benar maupun salah agar nomor
                # yang sama tidak dapat dipakai untuk spam dari browser ini.
                request.session['password_reset_last_sent_at'] = now.timestamp()
                request.session[PASSWORD_RESET_PHONE_KEY] = phone_key
                request.session.modified = True

                _clear_password_reset_step(request)
                request.session['password_reset_last_sent_at'] = now.timestamp()
                request.session[PASSWORD_RESET_PHONE_KEY] = phone_key
                if user:
                    otp = f'{secrets.randbelow(1000000):06d}'
                    PasswordResetRequest.objects.filter(user=user, used_at__isnull=True).update(used_at=now)
                    reset = PasswordResetRequest.objects.create(
                        user=user,
                        otp_hash=make_password(otp),
                        expires_at=now + timedelta(minutes=10),
                    )
                    send_whatsapp_to_user(
                        user,
                        f'Kode reset kata sandi SIPANDU Anda: {otp}. Kode berlaku 10 menit dan jangan diberikan kepada orang lain.',
                    )
                    request.session[PASSWORD_RESET_REQUEST_ID] = reset.pk
                    request.session[PASSWORD_RESET_STEP] = 'otp'
                    messages.success(request, 'OTP sudah dikirim ke WhatsApp. Masukkan OTP pada langkah berikutnya.')
                    request.session.modified = True
                    return redirect('accounts:password_reset')

                # Jangan membocorkan apakah nomor ada. Nomor lain tetap bisa
                # dicoba, sedangkan nomor yang sama akan melihat timer.
                messages.success(request, 'Jika nomor terdaftar, kode OTP sudah dikirim melalui WhatsApp.')
                return _render_password_reset_phone(request, cooldown_minutes, form, cooldown_minutes * 60)

            return _render_password_reset_phone(request, cooldown_minutes, form)

        if action == 'verify_otp':
            reset_id = request.session.get(PASSWORD_RESET_REQUEST_ID)
            reset = PasswordResetRequest.objects.filter(pk=reset_id).select_related('user').first()
            form = PasswordResetOtpForm(request.POST)
            if not reset or not reset.is_valid:
                _clear_password_reset_step(request)
                messages.error(request, 'Sesi OTP sudah kedaluwarsa. Silakan mulai lagi dengan nomor WhatsApp.')
                return _render_password_reset_phone(request, cooldown_minutes)
            if form.is_valid():
                if not check_password(form.cleaned_data['otp'], reset.otp_hash):
                    reset.attempts += 1
                    reset.save(update_fields=['attempts'])
                    if not reset.is_valid:
                        _clear_password_reset_step(request)
                        messages.error(request, 'Batas percobaan OTP tercapai. Silakan minta OTP baru setelah timer selesai.')
                        return _render_password_reset_phone(request, cooldown_minutes)
                    form.add_error('otp', 'OTP salah. Silakan periksa kembali kode WhatsApp Anda.')
                else:
                    request.session[PASSWORD_RESET_VERIFIED_ID] = reset.pk
                    request.session[PASSWORD_RESET_STEP] = 'password'
                    request.session.modified = True
                    return redirect('accounts:password_reset')

            otp_remaining = max(0, math.ceil((reset.expires_at - timezone.now()).total_seconds()))
            return render(request, 'accounts/password_reset.html', _reset_context(
                cooldown_minutes, 'otp', form,
                cooldown_remaining=_session_cooldown_remaining(request, None, cooldown_minutes),
                otp_remaining=otp_remaining,
            ))

        if action == 'save_password':
            reset_id = request.session.get(PASSWORD_RESET_VERIFIED_ID)
            reset = PasswordResetRequest.objects.filter(pk=reset_id).select_related('user').first()
            form = PasswordResetNewPasswordForm(request.POST)
            if not reset or not reset.is_valid or not reset.user or not reset.user.is_active:
                _clear_password_reset_step(request)
                messages.error(request, 'Sesi pemulihan sudah kedaluwarsa. Silakan mulai lagi.')
                return _render_password_reset_phone(request, cooldown_minutes)
            if form.is_valid():
                reset.user.set_password(form.cleaned_data['password'])
                reset.user.save(update_fields=['password'])
                reset.used_at = timezone.now()
                reset.save(update_fields=['used_at'])
                _clear_password_reset_step(request)
                request.session.pop('password_reset_last_sent_at', None)
                request.session.pop(PASSWORD_RESET_PHONE_KEY, None)
                request.session.modified = True
                messages.success(request, 'Kata sandi berhasil diubah. Silakan masuk dengan email dan kata sandi baru.')
                return redirect('accounts:login')
            return render(request, 'accounts/password_reset.html', _reset_context(
                cooldown_minutes, 'password', form,
                cooldown_remaining=_session_cooldown_remaining(request, None, cooldown_minutes),
            ))

        # Tetap dukung POST lama agar sesi pengguna yang masih membuka halaman
        # versi sebelumnya tidak rusak.
        if action == 'confirm_reset' or (not action and request.POST.get('otp')):
            form, reset = _legacy_password_reset_confirmation(request)
            if reset:
                reset.user.set_password(form.cleaned_data['password'])
                reset.user.save(update_fields=['password'])
                reset.used_at = timezone.now()
                reset.save(update_fields=['used_at'])
                messages.success(request, 'Kata sandi berhasil diubah. Silakan masuk dengan email dan kata sandi baru.')
                return redirect('accounts:login')
            return _render_password_reset_phone(request, cooldown_minutes, form)

    if step == 'otp':
        reset = PasswordResetRequest.objects.filter(pk=request.session.get(PASSWORD_RESET_REQUEST_ID)).first()
        if reset and reset.is_valid:
            return render(request, 'accounts/password_reset.html', _reset_context(
                cooldown_minutes, 'otp', PasswordResetOtpForm(),
                cooldown_remaining=_session_cooldown_remaining(request, None, cooldown_minutes),
                otp_remaining=max(0, math.ceil((reset.expires_at - timezone.now()).total_seconds())),
            ))
        _clear_password_reset_step(request)
        messages.warning(request, 'Sesi OTP sudah kedaluwarsa. Silakan minta OTP baru.')
    elif step == 'password':
        reset = PasswordResetRequest.objects.filter(pk=request.session.get(PASSWORD_RESET_VERIFIED_ID)).first()
        if reset and reset.is_valid:
            return render(request, 'accounts/password_reset.html', _reset_context(
                cooldown_minutes, 'password', PasswordResetNewPasswordForm(),
            ))
        _clear_password_reset_step(request)
        messages.warning(request, 'Sesi pemulihan sudah kedaluwarsa. Silakan mulai lagi.')

    return _render_password_reset_phone(
        request,
        cooldown_minutes,
        cooldown_remaining=_session_cooldown_remaining(request, None, cooldown_minutes),
    )


@admin_required
def admin_user_list_view(request):
    query = request.GET.get('q', '').strip()
    users = CustomUser.objects.select_related('wilayah').order_by('-date_joined')
    if query:
        users = users.filter(Q(first_name__icontains=query) | Q(email__icontains=query) | Q(no_hp__icontains=query) | Q(nik__icontains=query) | Q(username__icontains=query))
    return render(request, 'accounts/admin_user_list.html', {'users': users[:200], 'query': query})


@admin_required
def admin_user_edit_view(request, pk):
    user = get_object_or_404(CustomUser, pk=pk)
    if request.method == 'POST':
        form = AdminUserUpdateForm(request.POST, instance=user)
        if form.is_valid():
            changed_user = form.save(commit=False)
            if form.cleaned_data.get('new_password'):
                changed_user.set_password(form.cleaned_data['new_password'])
            changed_user.save()
            AuditLog.objects.create(actor=request.user, action='UPDATE_USER_ADMIN', module='accounts', details=f'Admin memperbarui akun pengguna #{user.pk}.', ip_address=request.META.get('REMOTE_ADDR', ''))
            messages.success(request, 'Data pengguna berhasil diperbarui.')
            return redirect('accounts:admin_user_list')
    else:
        form = AdminUserUpdateForm(instance=user)
    return render(request, 'accounts/admin_user_edit.html', {'form': form, 'managed_user': user})


@admin_required
@require_POST
def admin_user_delete_view(request, pk):
    user = get_object_or_404(CustomUser, pk=pk)
    if user.pk == request.user.pk or user.is_superuser:
        messages.error(request, 'Akun sendiri atau superuser tidak dapat dihapus dari halaman ini.')
        return redirect('accounts:admin_user_list')
    user_id = user.pk
    username = user.username
    AuditLog.objects.create(actor=request.user, action='DELETE_USER_ADMIN', module='accounts', details=f'Admin menghapus akun pengguna #{user_id} ({username}).', ip_address=request.META.get('REMOTE_ADDR', ''))
    user.delete()
    messages.success(request, 'Akun pengguna berhasil dihapus.')
    return redirect('accounts:admin_user_list')


def register_camera_view(request, kind):
    if request.user.is_authenticated:
        return redirect('core:dashboard')
    if kind not in {'ktp', 'wajah'}:
        return redirect('accounts:register')
    return render(request, 'accounts/register_camera.html', {'kind': kind})


@require_POST
def register_ktp_ocr_view(request):
    image = request.FILES.get('image')
    if not image:
        return JsonResponse({'ok': False, 'error': 'Gambar KTP tidak ditemukan.', 'code': 'image_invalid'}, status=400)
    if image.size > 2 * 1024 * 1024:
        return JsonResponse({'ok': False, 'error': 'Ukuran gambar KTP maksimal 2MB.', 'code': 'image_invalid'}, status=400)
    try:
        from PIL import Image, ImageOps

        image.seek(0)
        with Image.open(image) as opened:
            opened.verify()
        image.seek(0)
        with Image.open(image) as opened:
            corrected = ImageOps.exif_transpose(opened)
            if max(corrected.size) > 4096:
                return JsonResponse({'ok': False, 'error': 'Dimensi gambar terlalu besar. Silakan ambil ulang dengan kamera.', 'code': 'image_invalid'}, status=400)
        image.seek(0)
    except Exception:
        return JsonResponse({'ok': False, 'error': 'File yang dikirim bukan gambar KTP yang valid.', 'code': 'image_invalid'}, status=400)

    status = ocr_status()
    if status == 'unavailable':
        return JsonResponse({'ok': False, 'error': 'Mesin OCR belum tersedia di server.', 'code': 'ocr_unavailable'}, status=503)
    if status != 'ready':
        return JsonResponse({'ok': False, 'error': 'Mesin OCR sedang disiapkan. Coba lagi beberapa detik.', 'code': 'ocr_warming_up'}, status=503)
    try:
        fields = extract_ktp_fields(image)
    except ImportError:
        logger.exception('PaddleOCR tidak tersedia')
        return JsonResponse({'ok': False, 'error': 'Mesin OCR belum tersedia di server.', 'code': 'ocr_unavailable'}, status=503)
    except OCRBusy:
        return JsonResponse({'ok': False, 'error': 'Mesin OCR sedang dipakai pengguna lain. Coba lagi sebentar.', 'code': 'ocr_busy'}, status=503)
    except OCRTimeout:
        return JsonResponse({'ok': False, 'error': 'Pembacaan OCR melewati batas waktu. Silakan ambil ulang dengan KTP lebih dekat.', 'code': 'ocr_timeout'}, status=504)
    except Exception:
        logger.exception('PaddleOCR gagal memproses gambar KTP')
        return JsonResponse({'ok': False, 'error': 'OCR gagal membaca KTP. Pastikan seluruh KTP terlihat dan tidak buram.', 'code': 'ocr_unavailable'}, status=503)

    response = {key: fields.get(key) for key in ('ok', 'nik', 'name', 'nik_plausible', 'missing', 'code')}
    if settings.DEBUG:
        response['raw_text'] = fields.get('raw_text', [])
    if not fields.get('nik') and not fields.get('name'):
        response.update(ok=False, code='no_text' if not fields.get('raw_text') else 'fields_not_found', error='NIK dan nama belum terbaca. Silakan ambil ulang dengan KTP memenuhi bingkai.')
        return JsonResponse(response, status=422)
    if not fields.get('nik') or not fields.get('name'):
        response['error'] = 'Sebagian data terbaca. Mohon periksa ulang dan lengkapi field yang masih kosong.'
    return JsonResponse(response, status=200)


@login_required
def status_akun_view(request):
    """Halaman status verifikasi akun untuk warga (§10.2)"""
    verifikasi = getattr(request.user, 'verifikasi_identitas', None)
    return render(request, 'accounts/status_akun.html', {
        'verifikasi': verifikasi
    })


@admin_required
def admin_verifikasi_list_view(request):
    """Daftar warga yang menunggu verifikasi KTP & wajah oleh Admin Desa (§10.1, §23)"""
    pending_list = VerifikasiAkun.objects.filter(
        status=CustomUser.StatusAkun.PENDING_VERIFIKASI
    ).select_related('user', 'user__wilayah').order_by('-created_at')

    history_list = VerifikasiAkun.objects.exclude(
        status=CustomUser.StatusAkun.PENDING_VERIFIKASI
    ).select_related('user', 'user__wilayah').order_by('-verified_at')[:20]

    return render(request, 'accounts/admin_verifikasi_list.html', {
        'pending_list': pending_list,
        'history_list': history_list
    })


@admin_required
def admin_verifikasi_detail_view(request, pk):
    """
    Detail verifikasi KTP & wajah oleh Admin Desa (§10.1, §19 Data Privacy).
    Hanya Admin yang dapat mengakses foto KTP dan selfie ini.
    """
    item = get_object_or_404(VerifikasiAkun, pk=pk)
    user = item.user

    if request.method == 'POST':
        form = AdminVerifyAkunForm(request.POST)
        if form.is_valid():
            status = form.cleaned_data['status']
            catatan = form.cleaned_data['catatan']

            item.status = status
            item.catatan = catatan
            item.verified_by = request.user
            item.verified_at = timezone.now()
            item.save()

            user.status_akun = status
            if status == CustomUser.StatusAkun.DITOLAK:
                user.catatan_penolakan = catatan
            else:
                user.catatan_penolakan = ""
            user.save()

            # Buat notifikasi untuk warga
            if status == CustomUser.StatusAkun.AKTIF:
                Notifikasi.objects.create(
                    user=user,
                    judul="Akun Terverifikasi",
                    pesan="Selamat! Akun Anda telah berhasil diverifikasi oleh Admin Desa. Anda sekarang dapat mengajukan surat.",
                    link="/pengajuan/buat/"
                )
                wa_msg = (
                    f"Halo Bapak/Ibu *{user.get_full_name() or user.username}*,\n\n"
                    f"✅ *Selamat! Akun SIPANDU Anda Telah Terverifikasi & Aktif.*\n"
                    f"NIK: {user.masked_nik}\n\n"
                    f"Sekarang Anda dapat mengajukan permohonan surat keterangan desa secara digital melalui portal SIPANDU.\n\n"
                    f"Salam,\n_Pemerintah Desa Beru_"
                )
                send_whatsapp_to_user(user, wa_msg)
            else:
                Notifikasi.objects.create(
                    user=user,
                    judul="Verifikasi Akun Ditolak",
                    pesan=f"Mohon maaf, verifikasi akun Anda ditolak dengan alasan: {catatan}",
                    link="/accounts/status/"
                )
                wa_msg = (
                    f"Halo Bapak/Ibu *{user.get_full_name() or user.username}*,\n\n"
                    f"⚠️ *Pemberitahuan: Verifikasi Akun SIPANDU Ditolak*\n"
                    f"Alasan: {catatan}\n\n"
                    f"Silakan ulangi scan KTP dan face recognition melalui menu status akun SIPANDU.\n\n"
                    f"Salam,\n_Pemerintah Desa Beru_"
                )
                send_whatsapp_to_user(user, wa_msg)

            # Audit Log
            AuditLog.objects.create(
                actor=request.user,
                action=f"VERIFIKASI_AKUN_{status}",
                module="accounts",
                details=f"Verifikasi identitas warga {user.username} (NIK: {user.nik}) diubah menjadi {status}. Catatan: {catatan}",
                ip_address=request.META.get('REMOTE_ADDR', '')
            )

            messages.success(request, f"Verifikasi akun {user.get_full_name() or user.username} berhasil disimpan ({status}).")
            return redirect('accounts:admin_verifikasi_list')
    else:
        form = AdminVerifyAkunForm(initial={'status': item.status, 'catatan': item.catatan})

    return render(request, 'accounts/admin_verifikasi_detail.html', {
        'item': item,
        'target_user': user,
        'form': form
    })
