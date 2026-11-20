from django.urls import path
from apps.accounts import views

app_name = 'accounts'

urlpatterns = [
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('profil/', views.profile_view, name='profile'),
    path('lupa-password/', views.password_reset_view, name='password_reset'),
    path('register/', views.register_warga_view, name='register'),
    path('register/kamera/<str:kind>/', views.register_camera_view, name='register_camera'),
    path('register/ocr-ktp/', views.register_ktp_ocr_view, name='register_ktp_ocr'),
    path('status/', views.status_akun_view, name='status_akun'),
    path('admin/verifikasi/', views.admin_verifikasi_list_view, name='admin_verifikasi_list'),
    path('admin/verifikasi/<int:pk>/', views.admin_verifikasi_detail_view, name='admin_verifikasi_detail'),
    path('admin/pengguna/', views.admin_user_list_view, name='admin_user_list'),
    path('admin/pengguna/<int:pk>/edit/', views.admin_user_edit_view, name='admin_user_edit'),
    path('admin/pengguna/<int:pk>/hapus/', views.admin_user_delete_view, name='admin_user_delete'),
]
