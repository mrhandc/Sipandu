import io
import json
from datetime import timedelta
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings
from django.contrib.auth.hashers import make_password
from django.utils import timezone
from PIL import Image

from apps.accounts.models import CustomUser, PasswordResetRequest
from apps.accounts.services.ocr import OCRTimeout, parse_ocr_fields
from apps.accounts.views import register_ktp_ocr_view


def _image_file(content=b'not-an-image'):
    return SimpleUploadedFile('ktp.jpg', content, content_type='image/jpeg')


def _valid_image():
    stream = io.BytesIO()
    Image.new('RGB', (320, 200), 'white').save(stream, format='JPEG')
    return _image_file(stream.getvalue())


class OCRParserTests(TestCase):
    def parse(self, name='BUDI SANTOSO', *, boxes=None, texts=None):
        texts = texts or ['NIK', ': 3578012345670001', 'Nama', f': {name}']
        return parse_ocr_fields(texts, boxes)

    def test_fixture_names_containing_nik_are_not_rejected(self):
        for name in ('VERONIKA PUTRI', 'MONIKA SARI', 'NIKEN AYU LESTARI', 'ANIK SETYOWATI'):
            result = self.parse(name)
            self.assertEqual(result['nik'], '3578012345670001')
            self.assertEqual(result['name'], name)

    def test_label_is_not_used_as_name(self):
        for value in ('Gol. Darah', 'Tempat/Tgi Lahir', 'LAKI-LAKI'):
            result = self.parse(texts=['NIK', ': 3578012345670001', 'Nama', value, ': O'])
            self.assertEqual(result['name'], '')

    def test_geometry_order_can_be_shuffled(self):
        texts = ['Nama', 'BUDI SANTOSO', 'NIK', ': 3578012345670001']
        boxes = [[20, 100, 80, 120], [120, 100, 300, 120], [20, 50, 80, 70], [120, 50, 300, 70]]
        result = parse_ocr_fields(texts, boxes)
        self.assertEqual(result['nik'], '3578012345670001')
        self.assertEqual(result['name'], 'BUDI SANTOSO')

    def test_split_and_ocr_confused_nik_is_normalised(self):
        result = parse_ocr_fields(['NlK', ': 35780I2345670OO1', 'Nama : BUDI'])
        self.assertEqual(result['nik'], '3578012345670001')
        self.assertEqual(result['name'], 'BUDI')

    def test_spaced_nik_is_normalised(self):
        result = parse_ocr_fields(['NIK : 3578 0123 4567 0001', 'Nama : BUDI SANTOSO'])
        self.assertEqual(result['nik'], '3578012345670001')
        self.assertEqual(result['name'], 'BUDI SANTOSO')

    def test_preprocessing_sends_bgr_and_respects_side_limit(self):
        from apps.accounts.services import ocr

        seen = []

        class FakeEngine:
            def predict(self, array):
                seen.append(array)
                return []

        stream = io.BytesIO()
        Image.new('RGB', (5000, 2000), (10, 20, 30)).save(stream, format='JPEG')
        result = ocr.extract_ktp_fields(_image_file(stream.getvalue()), engine=FakeEngine())
        self.assertFalse(result['ok'])
        self.assertTrue(seen)
        self.assertLessEqual(max(seen[0].shape[:2]), 1280)
        self.assertEqual(seen[0][0, 0].tolist(), [30, 20, 10])

    def test_fields_from_two_passes_are_merged(self):
        from apps.accounts.services import ocr

        class FakeEngine:
            calls = 0

            def predict(self, array):
                self.calls += 1
                if self.calls == 1:
                    return [{'res': {'rec_texts': ['NIK', ': 3578012345670001'], 'rec_boxes': [[0, 0, 40, 20], [50, 0, 250, 20]]}}]
                return [{'res': {'rec_texts': ['Nama', ': BUDI SANTOSO'], 'rec_boxes': [[0, 0, 40, 20], [50, 0, 250, 20]]}}]

        result = ocr.extract_ktp_fields(_valid_image(), engine=FakeEngine())
        self.assertEqual(result['nik'], '3578012345670001')
        self.assertEqual(result['name'], 'BUDI SANTOSO')


class OCRViewTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def request(self, image):
        return self.factory.post('/accounts/register/ocr-ktp/', {'image': image})

    @staticmethod
    def payload(response):
        return json.loads(response.content)

    def test_non_image_is_rejected(self):
        response = register_ktp_ocr_view(self.request(_image_file()))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.payload(response)['code'], 'image_invalid')

    @override_settings(DEBUG=False)
    @patch('apps.accounts.views.ocr_status', return_value='ready')
    @patch('apps.accounts.views.extract_ktp_fields')
    def test_partial_response_does_not_expose_raw_text(self, extract, ready):
        extract.return_value = {
            'ok': True, 'nik': '3578012345670001', 'name': '',
            'nik_plausible': True, 'missing': ['name'], 'code': 'partial',
            'raw_text': ['PRIVATE TEXT'],
        }
        response = register_ktp_ocr_view(self.request(_valid_image()))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('raw_text', self.payload(response))
        self.assertEqual(self.payload(response)['code'], 'partial')

    @patch('apps.accounts.views.ocr_status', return_value='ready')
    @patch('apps.accounts.views.extract_ktp_fields', side_effect=TimeoutError)
    def test_unexpected_ocr_error_is_mapped_to_unavailable(self, extract, ready):
        response = register_ktp_ocr_view(self.request(_valid_image()))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.payload(response)['code'], 'ocr_unavailable')

    @patch('apps.accounts.views.ocr_status', return_value='ready')
    @patch('apps.accounts.views.extract_ktp_fields', side_effect=OCRTimeout)
    def test_ocr_timeout_is_mapped(self, extract, ready):
        response = register_ktp_ocr_view(self.request(_valid_image()))
        self.assertEqual(response.status_code, 504)
        self.assertEqual(self.payload(response)['code'], 'ocr_timeout')

    @patch('apps.accounts.views.ocr_status', return_value='ready')
    @patch('apps.accounts.views.extract_ktp_fields', side_effect=ImportError('paddle missing'))
    def test_import_error_is_mapped(self, extract, ready):
        response = register_ktp_ocr_view(self.request(_valid_image()))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.payload(response)['code'], 'ocr_unavailable')

    @patch('apps.accounts.views.ocr_status', return_value='warming')
    def test_warming_up_is_distinct(self, ready):
        response = register_ktp_ocr_view(self.request(_valid_image()))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.payload(response)['code'], 'ocr_warming_up')


class PasswordResetFlowTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            username='reset-user',
            password='old-password-123',
            first_name='Pengguna Uji',
            no_hp='081234567890',
            is_active=True,
        )

    @patch('apps.accounts.views.send_whatsapp_to_user')
    def test_request_otp_is_single_form_and_cooldown_blocks_spam(self, send_whatsapp):
        response = self.client.get('/accounts/lupa-password/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Kirim OTP WhatsApp')
        self.assertContains(response, 'Pulihkan Kata Sandi')

        payload = {'action': 'request_otp', 'no_hp': '081234567890'}
        response = self.client.post('/accounts/lupa-password/', payload, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PasswordResetRequest.objects.filter(user=self.user).count(), 1)
        send_whatsapp.assert_called_once()

        response = self.client.post('/accounts/lupa-password/', payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PasswordResetRequest.objects.filter(user=self.user).count(), 1)
        self.assertContains(response, 'ditahan sementara')

    @patch('apps.accounts.views.send_whatsapp_to_user')
    def test_password_reset_wizard_does_not_ask_phone_again(self, send_whatsapp):
        response = self.client.post('/accounts/lupa-password/', {
            'action': 'request_otp',
            'no_hp': '081234567890',
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Verifikasi OTP')
        self.assertNotContains(response, 'Nomor WhatsApp terdaftar')

        reset = PasswordResetRequest.objects.get(user=self.user)
        reset.otp_hash = make_password('123456')
        reset.save(update_fields=['otp_hash'])

        response = self.client.post('/accounts/lupa-password/', {
            'action': 'verify_otp',
            'otp': '123456',
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Simpan kata sandi baru')
        self.assertNotContains(response, 'Nomor WhatsApp terdaftar')

        response = self.client.post('/accounts/lupa-password/', {
            'action': 'save_password',
            'password': 'wizard-password-123',
            'password_confirm': 'wizard-password-123',
        })
        self.assertRedirects(response, '/accounts/login/')
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('wizard-password-123'))

    def test_valid_otp_changes_password(self):
        reset = PasswordResetRequest.objects.create(
            user=self.user,
            otp_hash=make_password('123456'),
            expires_at=timezone.now() + timedelta(minutes=10),
        )
        response = self.client.post('/accounts/lupa-password/', {
            'action': 'confirm_reset',
            'no_hp': '081234567890',
            'otp': '123456',
            'password': 'new-password-123',
            'password_confirm': 'new-password-123',
        })
        self.assertRedirects(response, '/accounts/login/')
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('new-password-123'))
        reset.refresh_from_db()
        self.assertIsNotNone(reset.used_at)
