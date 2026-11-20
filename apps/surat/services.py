import os
import io
import qrcode
from datetime import timedelta
from django.conf import settings
from django.utils import timezone
from django.urls import reverse
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image as RLImage, HRFlowable
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import cm
from apps.core.models import SuratBranding, SystemConfig
from apps.surat.models import Surat, LetterNumberSequence


def generate_qr_code_image(verify_url: str) -> io.BytesIO:
    """Menghasilkan buffer gambar QR Code untuk URL verifikasi (§14)"""
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=4,
        border=1,
    )
    qr.add_data(verify_url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    img.save(buffer, format='PNG')
    buffer.seek(0)
    return buffer


def terbitkan_surat_digital(pengajuan, request_host="127.0.0.1:8000") -> Surat:
    """
    Menerbitkan Surat Resmi:
    1. Penomoran concurrency-safe (§20)
    2. Perhitungan masa berlaku (§15.2)
    3. Generate PDF + QR Code verifikasi (§14)
    """
    jenis_surat = pengajuan.jenis_surat
    warga = pengajuan.warga
    desa = SystemConfig.get_value('NAMA_DESA', 'Desa Beru')
    kecamatan = SystemConfig.get_value('KECAMATAN', 'Kecamatan Sarirejo')
    kabupaten = SystemConfig.get_value('KABUPATEN', 'Kabupaten Lamongan')
    kode_desa = SystemConfig.get_value('KODE_DESA', 'DSA')
    branding = SuratBranding.get_solo()
    # Keep the legacy SystemConfig value working for existing installations where
    # the branding singleton was created with its placeholder default.
    nama_kades = (branding.nama_kepala_desa or '').strip()
    if nama_kades == 'Kepala Desa':
        nama_kades = ''
    nama_kades = nama_kades or SystemConfig.get_value('NAMA_KADES', 'Kepala Desa')
    alamat_kantor = branding.alamat_kantor or SystemConfig.get_value('ALAMAT_KANTOR', f'{desa}, {kecamatan}, {kabupaten}, Jawa Timur')
    nip_kades = branding.nip_kepala_desa or SystemConfig.get_value('NIP_KADES', '')

    # 1. Nomor surat concurrency safe (§20)
    nomor_surat = LetterNumberSequence.generate_next_number(jenis_surat, kode_desa=kode_desa)

    # 2. Tanggal terbit & kadaluarsa (§15)
    tgl_terbit = timezone.now().date()
    tgl_kadaluarsa = tgl_terbit + timedelta(days=jenis_surat.masa_berlaku_hari)

    # Buat record Surat
    surat = Surat.objects.create(
        nomor_surat=nomor_surat,
        pengajuan=pengajuan,
        jenis_surat=jenis_surat,
        warga=warga,
        tanggal_terbit=tgl_terbit,
        tanggal_kadaluarsa=tgl_kadaluarsa,
        status_surat=Surat.StatusSurat.AKTIF
    )

    # 3. Buat URL Verifikasi
    verify_path = reverse('surat:verifikasi_publik', kwargs={'uuid': str(surat.kode_verifikasi)})
    scheme = "http"
    verify_url = f"{scheme}://{request_host}{verify_path}"

    # 4. Generate PDF menggunakan ReportLab
    pdf_filename = f"surat_{pengajuan.id}_{surat.kode_verifikasi.hex[:8]}.pdf"
    pdf_dir = os.path.join(settings.MEDIA_ROOT, 'surat_pdf')
    os.makedirs(pdf_dir, exist_ok=True)
    pdf_filepath = os.path.join(pdf_dir, pdf_filename)

    doc = SimpleDocTemplate(
        pdf_filepath,
        pagesize=A4,
        rightMargin=2.0 * cm,
        leftMargin=2.0 * cm,
        topMargin=1.5 * cm,
        bottomMargin=1.5 * cm
    )

    styles = getSampleStyleSheet()
    
    # Custom styles
    style_kop_kab = ParagraphStyle('KopKab', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=12, leading=15, alignment=1)
    style_kop_desa = ParagraphStyle('KopDesa', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=14, leading=17, alignment=1)
    style_kop_sub = ParagraphStyle('KopSub', parent=styles['Normal'], fontName='Helvetica', fontSize=9, leading=12, alignment=1)
    style_title = ParagraphStyle('Title', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=12, leading=14, alignment=1)
    style_subtitle = ParagraphStyle('SubTitle', parent=styles['Normal'], fontName='Helvetica', fontSize=10, leading=12, alignment=1)
    style_body = ParagraphStyle('Body', parent=styles['Normal'], fontName='Helvetica', fontSize=10, leading=14, alignment=4)
    style_label = ParagraphStyle('Label', parent=styles['Normal'], fontName='Helvetica', fontSize=10, leading=14)
    style_val = ParagraphStyle('Val', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=10, leading=14)
    style_qr_note = ParagraphStyle('QRNote', parent=styles['Normal'], fontName='Helvetica', fontSize=7, leading=9, alignment=1)
    style_ttd = ParagraphStyle('TTD', parent=styles['Normal'], fontName='Helvetica', fontSize=10, leading=14, alignment=1)

    elements = []

    # Kop surat fleksibel: logo kiri/kanan dapat diatur Admin.
    def logo_flowable(field):
        try:
            return RLImage(field.path, width=1.8 * cm, height=1.8 * cm) if field and field.name else ''
        except (AttributeError, OSError):
            return ''

    kop_center = [
        Paragraph(f"PEMERINTAH {kabupaten.upper()}", style_kop_kab),
        Paragraph(f"KECAMATAN {kecamatan.upper()}", style_kop_kab),
        Paragraph(f"KANTOR KEPALA {desa.upper()}", style_kop_desa),
        Paragraph(f"Alamat: {alamat_kantor}", style_kop_sub),
    ]
    kop_table = Table([[logo_flowable(branding.logo_kiri), kop_center, logo_flowable(branding.logo_kanan)]], colWidths=[2.2 * cm, 12.6 * cm, 2.2 * cm])
    kop_table.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('ALIGN', (0, 0), (-1, -1), 'CENTER')]))
    elements.append(kop_table)
    elements.append(Spacer(1, 4))
    elements.append(HRFlowable(width="100%", thickness=2, color=colors.black, spaceBefore=1, spaceAfter=1))
    elements.append(HRFlowable(width="100%", thickness=0.8, color=colors.black, spaceBefore=0, spaceAfter=14))

    # Judul Surat
    elements.append(Paragraph(f"<u>{jenis_surat.nama.upper()}</u>", style_title))
    elements.append(Paragraph(f"Nomor: {nomor_surat}", style_subtitle))
    elements.append(Spacer(1, 14))

    # Paragraf Pembuka
    pembuka = (
        f"Yang bertanda tangan di bawah ini Kepala {desa}, {kecamatan}, {kabupaten}, "
        f"dengan ini menerangkan bahwa:"
    )
    elements.append(Paragraph(pembuka, style_body))
    elements.append(Spacer(1, 8))

    # Tabel Data Pemohon
    wilayah_str = str(warga.wilayah) if warga.wilayah else "-"
    data_pemohon = [
        [Paragraph("Nama Lengkap", style_label), Paragraph(":", style_label), Paragraph(warga.get_full_name() or warga.username, style_val)],
        [Paragraph("NIK", style_label), Paragraph(":", style_label), Paragraph(warga.nik or "-", style_val)],
        [Paragraph("Nomor Telepon", style_label), Paragraph(":", style_label), Paragraph(warga.no_hp or "-", style_label)],
        [Paragraph("Alamat / Domisili", style_label), Paragraph(":", style_label), Paragraph(f"{warga.alamat} ({wilayah_str})", style_label)],
        [Paragraph("Keperluan", style_label), Paragraph(":", style_label), Paragraph(pengajuan.keperluan, style_label)],
    ]

    # Data Tambahan spesifik surat
    if pengajuan.data_tambahan:
        for k, v in pengajuan.data_tambahan.items():
            label = k.replace('_', ' ').capitalize()
            data_pemohon.append([
                Paragraph(label, style_label),
                Paragraph(":", style_label),
                Paragraph(str(v), style_label)
            ])

    t_pemohon = Table(data_pemohon, colWidths=[4.2 * cm, 0.6 * cm, 11.5 * cm])
    t_pemohon.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
        ('TOPPADDING', (0, 0), (-1, -1), 2),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
    ]))
    elements.append(t_pemohon)
    elements.append(Spacer(1, 10))

    # Keterangan Substantif
    isi_keterangan = (
        f"Berdasarkan data kependudukan dan hasil verifikasi berjenjang RT/RW, yang bersangkutan "
        f"benar-benar merupakan warga {desa} dan memenuhi seluruh kriteria administrasi untuk "
        f"diberikan <b>{jenis_surat.nama}</b>."
    )
    elements.append(Paragraph(isi_keterangan, style_body))
    elements.append(Spacer(1, 6))

    penutup = (
        f"Demikian surat keterangan ini dibuat dengan sebenarnya agar dapat dipergunakan sebagaimana mestinya. "
        f"Surat ini berlaku mulai tanggal <b>{tgl_terbit.strftime('%d-%m-%Y')}</b> sampai dengan <b>{tgl_kadaluarsa.strftime('%d-%m-%Y')}</b>."
    )
    elements.append(Paragraph(penutup, style_body))
    elements.append(Spacer(1, 20))

    # Tanda Tangan, Stempel, QR TTD Pemerintah & QR Verifikasi (§14)
    qr_img_buffer = generate_qr_code_image(verify_url)
    qr_flowable = RLImage(qr_img_buffer, width=2.4 * cm, height=2.4 * cm)

    qr_cell = [
        qr_flowable,
        Spacer(1, 2),
        Paragraph("<b>Pindai untuk Verifikasi Keaslian</b>", style_qr_note),
        Paragraph(f"UUID: {str(surat.kode_verifikasi)[:13]}...", style_qr_note)
    ]
    ttd_cell = [
        Paragraph(f"{desa}, {tgl_terbit.strftime('%d %B %Y')}", style_ttd),
        Paragraph(f"<b>Kepala {desa}</b>", style_ttd),
        Spacer(1, 4),
    ]

    # TTD dan stempel dapat dipakai bersama. Jika salah satunya kosong,
    # aset yang tersedia tetap ditampilkan tanpa membuat ruang kosong aneh.
    ttd_image = ''
    stempel_image = ''
    try:
        if branding.ttd_kades and branding.ttd_kades.name:
            ttd_image = RLImage(branding.ttd_kades.path, width=4.2 * cm, height=1.8 * cm)
    except (AttributeError, OSError):
        ttd_image = ''
    try:
        if branding.stempel and branding.stempel.name:
            stempel_image = RLImage(branding.stempel.path, width=2.6 * cm, height=2.6 * cm)
    except (AttributeError, OSError):
        stempel_image = ''

    if ttd_image or stempel_image:
        asset_table = Table([[ttd_image, stempel_image]], colWidths=[4.3 * cm, 2.8 * cm])
        asset_table.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
        ]))
        ttd_cell.append(asset_table)
    else:
        ttd_cell.append(Spacer(1, 38))

    try:
        if branding.qr_ttd_pemerintah and branding.qr_ttd_pemerintah.name:
            ttd_cell.extend([
                Spacer(1, 3),
                RLImage(branding.qr_ttd_pemerintah.path, width=2.2 * cm, height=2.2 * cm),
                Paragraph('<b>QR Tanda Tangan Pemerintah</b>', style_qr_note),
            ])
    except (AttributeError, OSError):
        pass

    ttd_cell.extend([
        Paragraph(f"<b><u>{nama_kades}</u></b>", style_ttd),
        Paragraph(f"NIP. {nip_kades}", style_ttd) if nip_kades else Spacer(1, 1),
    ])

    t_footer = Table([[qr_cell, "", ttd_cell]], colWidths=[6 * cm, 3 * cm, 7 * cm])
    t_footer.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (0, 0), (0, 0), 'CENTER'),
        ('ALIGN', (2, 0), (2, 0), 'CENTER'),
    ]))
    elements.append(t_footer)

    doc.build(elements)

    surat.file_pdf = f"surat_pdf/{pdf_filename}"
    surat.save(update_fields=['file_pdf'])

    return surat
