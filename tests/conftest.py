"""Добавляет корень проекта в sys.path, чтобы тесты могли импортировать utils, filters, stats."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
