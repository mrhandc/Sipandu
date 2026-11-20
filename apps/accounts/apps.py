from django.apps import AppConfig
import os
import sys
import threading


class AccountsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.accounts'
    verbose_name = 'Autentikasi & Akun'

    def ready(self):
        """Warm PaddleOCR outside the first user request when configured."""
        if os.getenv('OCR_WARMUP_ON_START', '1' if os.getenv('DEBUG', 'True') == 'True' else '0') != '1':
            return
        command = os.path.basename(sys.argv[0]).lower()
        skipped = {'migrate', 'makemigrations', 'test', 'shell', 'check', 'collectstatic'}
        server_commands = {'wsgi.py', 'asgi.py', 'gunicorn', 'uvicorn', 'daphne'}
        if any(argument in skipped for argument in sys.argv[1:]) or command not in {'manage.py', *server_commands}:
            return
        if command == 'manage.py':
            if not sys.argv[1:] or sys.argv[1] != 'runserver':
                return
            # runserver's parent must not load a second model.  --noreload
            # has no child process, so it is allowed directly.
            if 'runserver' in sys.argv[1:] and '--noreload' not in sys.argv[1:] and os.environ.get('RUN_MAIN') != 'true':
                return
            if 'runserver' not in sys.argv[1:] and os.environ.get('RUN_MAIN') not in {'true', None}:
                return

        def load():
            try:
                from apps.accounts.services.ocr import warmup_ocr_engine
                warmup_ocr_engine()
            except Exception:
                import logging
                logging.getLogger(__name__).exception('PaddleOCR warmup gagal')

        threading.Thread(target=load, name='sipandu-ocr-warmup', daemon=True).start()
