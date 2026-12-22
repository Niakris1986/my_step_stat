# Точка входа — делегирует всю логику в stepik_sync.py.
# app.py импортирует этот модуль и вызывает stepik_debug.main().
from stepik_sync import main  # noqa: F401

if __name__ == "__main__":
    main()
