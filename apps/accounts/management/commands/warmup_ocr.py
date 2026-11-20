import io
import time

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Memuat model PaddleOCR dan menjalankan satu inferensi pemanasan.'

    def handle(self, *args, **options):
        started = time.perf_counter()
        import_started = time.perf_counter()
        try:
            import numpy as np
            from PIL import Image
            from apps.accounts.services import ocr
            ocr._configure_paddlex_environment()
            from paddleocr import PaddleOCR  # noqa: F401
        except ImportError as exc:
            raise CommandError(f'PaddleOCR tidak tersedia: {exc}') from exc
        self.stdout.write(f'import paddleocr: {time.perf_counter() - import_started:.3f}s')

        pipeline_started = time.perf_counter()
        engine = ocr.warmup_ocr_engine()
        self.stdout.write(f'pembuatan pipeline/model: {time.perf_counter() - pipeline_started:.3f}s')

        image = np.zeros((96, 192, 3), dtype=np.uint8)
        predict_started = time.perf_counter()
        ocr._run_engine(engine, image)
        self.stdout.write(f'inferensi pemanasan: {time.perf_counter() - predict_started:.3f}s')
        self.stdout.write(self.style.SUCCESS(f'total warmup: {time.perf_counter() - started:.3f}s'))
