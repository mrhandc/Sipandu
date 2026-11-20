import io
import os
import time
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError


CONFIGS = {
    'baseline': ('PP-OCRv6_medium_det', 'PP-OCRv6_medium_rec'),
    'A': ('PP-OCRv5_mobile_det', 'en_PP-OCRv5_mobile_rec'),
    'B': ('PP-OCRv6_small_det', 'PP-OCRv6_small_rec'),
    'C': ('PP-OCRv4_mobile_det', 'en_PP-OCRv4_mobile_rec'),
}


def _masked_nik(value):
    return f'{value[:6]}******{value[-4:]}' if value and len(value) >= 10 else '-'


def _short_name(value):
    value = (value or '').strip()
    return f'{value[:3]}…' if value else '-'


class Command(BaseCommand):
    help = 'Ukur import, pembuatan pipeline, pass OCR, parsing, dan total.'

    def add_arguments(self, parser):
        parser.add_argument('--image', action='append', dest='images', required=True, help='Path gambar KTP; boleh diulang.')
        parser.add_argument('--config', choices=CONFIGS, default='B')

    def handle(self, *args, **options):
        config = options['config']
        det, rec = CONFIGS[config]
        os.environ['OCR_DET_MODEL'] = det
        os.environ['OCR_REC_MODEL'] = rec
        os.environ.setdefault('OCR_ENABLE_MKLDNN', '0')
        os.environ.setdefault('OCR_DET_LIMIT_SIDE_LEN', '960')

        import_started = time.perf_counter()
        from apps.accounts.services import ocr
        ocr._configure_paddlex_environment()
        try:
            import paddleocr  # noqa: F401
        except ImportError as exc:
            raise CommandError(f'PaddleOCR tidak tersedia: {exc}') from exc
        import_seconds = time.perf_counter() - import_started

        # A command is one process/config, so resetting is safe and makes the
        # selected model explicit even if Django's app warmup was disabled.
        ocr._ocr = None
        pipeline_started = time.perf_counter()
        engine = ocr._get_ocr()
        pipeline_seconds = time.perf_counter() - pipeline_started
        self.stdout.write(f'config={config} det={det} rec={rec}')
        self.stdout.write(f'import paddleocr: {import_seconds:.3f}s')
        self.stdout.write(f'pembuatan pipeline/model: {pipeline_seconds:.3f}s')

        for image_path in options['images']:
            path = Path(image_path)
            if not path.is_file():
                raise CommandError(f'File tidak ditemukan: {path}')
            total_started = time.perf_counter()
            metrics = {}
            with path.open('rb') as image:
                result = ocr.extract_ktp_fields(image, engine=engine, metrics=metrics)
            total = time.perf_counter() - total_started
            passes = ', '.join(f'{value:.3f}s' for value in metrics.get('pass_times', [])) or '-'
            self.stdout.write(
                f'{path.name}: pass_predict=[{passes}] parse={metrics.get("parse_seconds", "belum diukur")} '
                f'total={total:.3f}s nik={_masked_nik(result.get("nik", ""))} '
                f'name_hint={_short_name(result.get("name", ""))} code={result.get("code")}'
            )
