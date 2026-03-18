# clin_rec_parser

Парсер реестра клинических рекомендаций Минздрава РФ.

## Что делает

1. Забирает таблицу КР через `GetJsonClinrecsFilterV2`.
2. Для каждой записи получает карточку `GetClinrec2`.
3. Сохраняет полный объект по каждой КР в отдельный JSON-файл.
4. Формирует реестр прохода.
5. На новом проходе удаляет файлы КР, которых нет в новом реестре.

## Формат выхода

По умолчанию результат пишется в папку `data`:

- `data/registry.json` — реестр прохода.
- `data/records/<code_version>.json` — отдельный файл на каждую КР.
  - Пример имени: `340_2.json`.

### Что есть в `registry.json`

- `run_started_at`, `run_finished_at`
- `records_total`
- `deleted_stale_record_files` — какие старые файлы удалены в этом проходе
- `records[]` — краткая информация по каждой КР:
  - `crawl_index`, `code`, `version`, `code_version`
  - `record_file`
  - `processed_at`
  - `has_error`

### Что есть в `data/records/<code_version>.json`

- Метаданные КР (`code`, `version`, `name`, и т.д.)
- `view_url` — ссылка вида `https://cr.minzdrav.gov.ru/view-cr/<code_version>#doc_b`
- `view_cr_text` — полный текст документа в плейнтексте
- `algorithm_doc_b` — отдельный парсинг блока `doc_b`
- `schemes` / `schemes_total` (если не отключено)
- `run_started_at`, `processed_at`

## Запуск

```bash
cd "/home/ustsl/Desktop/imvo crm/modules/clin_rec_parser"
.venv/bin/python parse_clinrec_algorithms.py
```

Примеры:

```bash
# тест на 5 записей
.venv/bin/python parse_clinrec_algorithms.py --max-records 5

# без загрузки структурированных схем
.venv/bin/python parse_clinrec_algorithms.py --skip-schemes

# своя папка для выхода
.venv/bin/python parse_clinrec_algorithms.py --data-dir /tmp/clin_data
```

## Полезные флаги

- `--max-records N` — ограничить количество КР
- `--workers N` — параллелизм
- `--algorithm-text-limit N` — ограничить длину текстовых полей (0 = без лимита)
- `--skip-schemes` — не ходить в `GetSchemeJson`
- `--include-doc-g` — добавить парсинг раздела `doc_g`
- `--data-dir PATH` — папка результата
- `--registry-name NAME` — имя файла реестра
