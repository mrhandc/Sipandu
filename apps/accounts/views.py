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
    UserContactForm,
    UsernameOrEmailAuthenticationForm,
    WargaRegistrationForm,
)
from apps.accounts.decorators import admin_required
from apps.core.models import AuditLog, Notifikasi, SystemConfig
from apps.core.services.whatsapp import send_whatsapp_to_user, send_whatsapp_to_role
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


def password_reset_view(request):
    form = PasswordResetForm(request.POST or None)
    cooldown_minutes = max(0, SystemConfig.get_int('PASSWORD_RESET_COOLDOWN_MINUTES', 3))
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'request_otp':
            if form.validate_request():
                now = timezone.now()
                last_sent_at = request.session.get('password_reset_last_sent_at')
                session_locked_until = None
                if last_sent_at and cooldown_minutes:
                    session_locked_until = float(last_sent_at) + (cooldown_minutes * 60)

                if session_locked_until and now.timestamp() < session_locked_until:
                    remaining = math.ceil(session_locked_until - now.timestamp())
                    messages.warning(request, f'Permintaan OTP ditahan sementara. Coba lagi dalam {max(1, math.ceil(remaining / 60))} menit.')
                else:
                    user = CustomUser.objects.filter(no_hp__in=_phone_candidates(form.cleaned_data['no_hp']), is_active=True).first()
                    user_locked_until = None
                    if user and cooldown_minutes:
                        last_reset = PasswordResetRequest.objects.filter(user=user).order_by('-created_at').first()
                        if last_reset:
                            user_locked_until = last_reset.created_at.timestamp() + (cooldown_minutes * 60)

                    if user_locked_until and now.timestamp() < user_locked_until:
                        remaining = math.ceil(user_locked_until - now.timestamp())
                        messages.warning(request, f'Permintaan OTP ditahan sementara. Coba lagi dalam {max(1, math.ceil(remaining / 60))} menit.')
                    else:
                        # Simpan cooldown di session juga agar nomor tidak terdaftar
                        # tetap tidak dapat dipakai untuk spam berulang dari browser yang sama.
                        request.session['password_reset_last_sent_at'] = now.timestamp()
                        request.session.modified = True
                        if user:
                            otp = f'{secrets.randbelow(1000000):06d}'
                            PasswordResetRequest.objects.filter(user=user, used_at__isnull=True).update(used_at=now)
                            PasswordResetRequest.objects.create(
                                user=user,
                                otp_hash=make_password(otp),
                                expires_at=now + timedelta(minutes=10),
                            )
                            send_whatsapp_to_user(user, f'Kode reset kata sandi SIPANDU Anda: {otp}. Kode berlaku 10 menit dan jangan diberikan kepada orang lain.')
                        # Jangan membocorkan apakah nomor terdaftar.
                        messages.success(request, 'Jika nomor terdaftar, kode OTP sudah dikirim melalui WhatsApp.')
                        form = PasswordResetForm()
        elif action == 'confirm_reset':
            if form.validate_confirmation():
                user = CustomUser.objects.filter(no_hp__in=_phone_candidates(form.cleaned_data['no_hp']), is_active=True).first()
                reset = PasswordResetRequest.objects.filter(user=user, used_at__isnull=True).first() if user else None
                if not reset or not reset.is_valid or not check_password(form.cleaned_data['otp'], reset.otp_hash):
                    if reset:
                        reset.attempts += 1
                        reset.save(update_fields=['attempts'])
                    form.add_error('otp', 'OTP salah atau sudah kedaluwarsa.')
                else:
                    user.set_password(form.cleaned_data['password'])
                    user.save(update_fields=['password'])
                    reset.used_at = timezone.now()
                    reset.save(update_fields=['used_at'])
                    messages.success(request, 'Kata sandi berhasil diubah. Silakan masuk dengan email dan kata sandi baru.')
                    return redirect('accounts:login')
    return render(request, 'accounts/password_reset.html', {'form': form, 'cooldown_minutes': cooldown_minutes})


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
