import os
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, Http404, FileResponse
from django.contrib import messages
from django.utils import timezone
from django.conf import settings
from django.views.decorators.http import require_POST
from django.views.decorators.clickjacking import xframe_options_sameorigin
from apps.surat.models import Surat, JenisSurat
from apps.accounts.decorators import warga_required, admin_required, petugas_required
from apps.core.models import AuditLog, SystemConfig
from apps.surat.services import refresh_surat_pdf, schedule_pdf_cleanup
from apps.surat.forms import (
    JenisSuratForm,
    FormFieldSuratFormSet,
    PersyaratanSuratFormSet,
)


def verifikasi_publik_view(request, uuid):
    """
    Halaman Publik Verifikasi Keaslian Surat Digital SIPANDU (§14).
    Dapat diakses oleh siapa saja via scan QR Code.
    """
    surat = get_object_or_404(Surat, kode_verifikasi=uuid)
    surat.update_expiration_status()

    return render(request, 'surat/verifikasi_publik.html', {
        'surat': surat,
        'is_valid': surat.is_currently_valid
    })


@warga_required
def daftar_surat_saya_view(request):
    """Daftar surat yang telah diterbitkan untuk warga login (§15.3, §23)"""
    surat_list = Surat.objects.filter(warga=request.user).select_related('jenis_surat', 'pengajuan')
    for s in surat_list:
        s.update_expiration_status()

    return render(request, 'surat/daftar_surat_saya.html', {
        'surat_list': surat_list
    })


@login_required
@xframe_options_sameorigin
def download_pdf_view(request, pk):
    """Buat PDF terbaru saat dibuka, lalu sajikan sebagai file sementara."""
    surat = get_object_or_404(Surat, pk=pk)

    # Permission check: Warga hanya bisa download suratnya sendiri, Petugas bisa lihat
    if request.user.is_warga and surat.warga != request.user:
        messages.error(request, "Anda tidak memiliki hak untuk mengunduh dokumen ini.")
        return redirect('surat:surat_saya')

    # Selalu render ulang agar logo, tanda tangan, stempel, QR, dan perubahan
    # template terbaru langsung dipakai tanpa membuat Surat/nomor baru.
    surat = refresh_surat_pdf(surat, request_host=request.get_host())
    if not surat.file_pdf or not os.path.exists(surat.file_pdf.path):
        raise Http404("Dokumen PDF gagal dibuat.")

    ttl_seconds = max(60, SystemConfig.get_int('SURAT_PDF_TEMP_TTL_SECONDS', 300))
    schedule_pdf_cleanup(surat.file_pdf.path, ttl_seconds)

    return FileResponse(
        open(surat.file_pdf.path, 'rb'),
        content_type='application/pdf',
        as_attachment=False,
        filename=os.path.basename(surat.file_pdf.name),
    )


@petugas_required
def admin_daftar_surat_view(request):
    """Daftar seluruh surat terbit untuk petugas desa (§23)."""
    surat_list = Surat.objects.all().select_related('warga', 'jenis_surat', 'pengajuan').order_by('-tanggal_terbit')
    for s in surat_list:
        s.update_expiration_status()

    return render(request, 'surat/admin_daftar_surat.html', {
        'surat_list': surat_list
    })


@admin_required
def admin_jenis_list_view(request):
    jenis_list = JenisSurat.objects.prefetch_related('form_fields', 'daftar_persyaratan').order_by('nama')
    return render(request, 'surat/admin_jenis_list.html', {'jenis_list': jenis_list})


@admin_required
def admin_jenis_edit_view(request, pk=None):
    jenis = get_object_or_404(JenisSurat, pk=pk) if pk else None
    form_instance = jenis or JenisSurat()
    if request.method == 'POST':
        form = JenisSuratForm(request.POST, instance=jenis)
        field_formset = FormFieldSuratFormSet(request.POST, instance=form_instance, prefix='fields')
        requirement_formset = PersyaratanSuratFormSet(request.POST, instance=form_instance, prefix='requirements')
        if form.is_valid() and field_formset.is_valid() and requirement_formset.is_valid():
            saved = form.save()
            field_formset.instance = saved
            field_formset.save()
            requirement_formset.instance = saved
            requirement_formset.save()
            AuditLog.objects.create(actor=request.user, action='UPDATE_JENIS_SURAT', module='surat', details=f'Admin menyimpan jenis surat {saved.kode}.', ip_address=request.META.get('REMOTE_ADDR', ''))
            messages.success(request, 'Jenis surat, data formulir, dan persyaratan berhasil disimpan.')
            return redirect('surat:admin_jenis_list')
    else:
        form = JenisSuratForm(instance=jenis)
        field_formset = FormFieldSuratFormSet(instance=form_instance, prefix='fields')
        requirement_formset = PersyaratanSuratFormSet(instance=form_instance, prefix='requirements')
    return render(request, 'surat/admin_jenis_edit.html', {
        'form': form,
        'jenis': jenis,
        'field_formset': field_formset,
        'requirement_formset': requirement_formset,
    })


@admin_required
@require_POST
def admin_jenis_delete_view(request, pk):
    jenis = get_object_or_404(JenisSurat, pk=pk)
    if jenis.surat_diterbitkan.exists() or jenis.pengajuan_list.exists():
        messages.error(request, 'Jenis surat yang sudah dipakai tidak dapat dihapus. Nonaktifkan saja.')
    else:
        AuditLog.objects.create(actor=request.user, action='DELETE_JENIS_SURAT', module='surat', details=f'Admin menghapus jenis surat {jenis.kode}.', ip_address=request.META.get('REMOTE_ADDR', ''))
        jenis.delete()
        messages.success(request, 'Jenis surat berhasil dihapus.')
    return redirect('surat:admin_jenis_list')


@admin_required
def admin_batalkan_surat_view(request, pk):
    """
    Jalur Pengecualian Admin Desa (§15.4):
    Membatalkan status surat lama menjadi DIBATALKAN secara manual
    dengan catatan wajib di AUDIT_LOG, sehingga warga dapat mengajukan surat baru.
    """
    surat = get_object_or_404(Surat, pk=pk)

    if request.method == 'POST':
        alasan = request.POST.get('alasan_pembatalan', '').strip()
        if not alasan:
            messages.error(request, "Alasan pembatalan wajib diisi untuk catatan audit (§15.4).")
            return redirect('surat:admin_daftar_surat')

        surat.status_surat = Surat.StatusSurat.DIBATALKAN
        surat.catatan_pembatalan = alasan
        surat.dibatalkan_oleh = request.user
        surat.dibatalkan_pada = timezone.now()
        surat.save()

        # Audit Log
        AuditLog.objects.create(
            actor=request.user,
            action="PENGEQUALIAN_BATAL_SURAT",
            module="surat",
            details=f"Admin membatalkan surat #{surat.nomor_surat} milik {surat.warga.username}. Alasan: {alasan}",
            ip_address=request.META.get('REMOTE_ADDR', '')
        )

        messages.success(request, f"Surat {surat.nomor_surat} berhasil dibatalkan. Warga sekarang dapat mengajukan surat baru.")
        return redirect('surat:admin_daftar_surat')

    return render(request, 'surat/admin_batalkan_surat_confirm.html', {'surat': surat})
