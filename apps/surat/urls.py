from django.urls import path
from apps.surat import views

app_name = 'surat'

urlpatterns = [
    path('verifikasi/<uuid:uuid>/', views.verifikasi_publik_view, name='verifikasi_publik'),
    path('saya/', views.daftar_surat_saya_view, name='surat_saya'),
    path('download/<int:pk>/', views.download_pdf_view, name='download_pdf'),
    path('admin/kelola/', views.admin_daftar_surat_view, name='admin_daftar_surat'),
    path('admin/jenis/', views.admin_jenis_list_view, name='admin_jenis_list'),
    path('admin/jenis/baru/', views.admin_jenis_edit_view, name='admin_jenis_create'),
    path('admin/jenis/<int:pk>/edit/', views.admin_jenis_edit_view, name='admin_jenis_edit'),
    path('admin/jenis/<int:pk>/hapus/', views.admin_jenis_delete_view, name='admin_jenis_delete'),
    path('admin/batalkan/<int:pk>/', views.admin_batalkan_surat_view, name='admin_batalkan_surat'),
]
