import logging
import sys
from pathlib import Path

def setup_logger(name: str = "SAMURAI") -> logging.Logger:
    logger = logging.getLogger(name)
    
    # جلوگیری از اضافه شدن چندباره هندلرها
    if logger.handlers:
        return logger

    logger.setLevel(logging.DEBUG)

    # فرمت‌بندی لاگ‌ها
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)-12s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )

    # هندلر کنسول
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)

    # هندلر فایل
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)
    file_handler = logging.FileHandler(log_dir / "samurai_system.log", encoding='utf-8')
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)

    logger.addHandler(console_handler)
    logger.addHandler(file_handler)

    return logger

# نمونه‌سازی گلوبال
logger = setup_logger()
