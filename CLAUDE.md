# CODE RECALL: карта проекта для Claude

Личный тренажёр «написать код по памяти»: задачи с эталоном и тестами, мини-IDE, повторения по FSRS.
Что делать дальше: [PLAN.md](PLAN.md). Карта файлов: раздел «Структура» в [README.ru.md](README.ru.md).
Как устроено для пользователя: [docs/ИНСТРУКЦИЯ.md](docs/ИНСТРУКЦИЯ.md).

## Запуск

```bash
python3 -m venv .venv && source .venv/bin/activate   # Python 3.10+
pip install -r requirements.txt
pip install numpy scikit-learn matplotlib pillow torch torchvision   # нужны задачам, в requirements.txt их нет
python run.py                                        # http://127.0.0.1:8000
```

Для экспериментов бери отдельную папку данных, чтобы не тронуть настоящую историю повторений:

```bash
CODE_RECALL_DATA=/tmp/crdata PORT=8123 NO_BROWSER=1 python run.py
```

## Проверки

```bash
python content/build.py run recall           # одна задача, оба режима
python content/build.py run recall:scratch   # один режим
python content/build.py run all              # все эталоны; стены defect_* обучают CNN и идут минутами
```

Стенам `defect_baseline` и `defect_comparison` нужны картинки. Их нет в git, создай один раз:

```bash
python content/tools/make_defects.py content/tasks/defect_baseline/data/images
python content/tools/make_defects.py content/tasks/defect_comparison/data/images
```

Тестов самого приложения (`backend/`, `frontend/`) пока нет. После правки бэкенда проверяй сценарий руками
на отдельной папке данных: загрузить задачу, начать, проверить, сдать, посмотреть дату повтора.

## Правила, которые легко нарушить

- `data/` в корне: база, задачи и попытки пользователя. Не удалять, не коммитить, не использовать для опытов.
- Расписание не правится напрямую: `review.replay` пересчитывает его по истории попыток.
- Режимы `library` и `scratch` независимы: у каждого свой эталон, свои тесты и своё расписание.
- Файлы `test_rules.py`, `test_library_rules.py`, `likelib.py`, `optimlib.py` внутри `content/tasks/*/tests/` —
  копии. Правь оригинал в `content/common/`, затем запусти `python content/build.py prepare`.
- `docs/ИНСТРУКЦИЯ.md` собирается из `docs/ИНСТРУКЦИЯ.src.md` скриптом `content/tools/docs_shots.py`. Правь `.src.md`.
- Фронтенд без сборки. После правки JS или CSS подними номер `?v=N` во всех строках `frontend/index.html`,
  иначе браузер возьмёт старый файл из кэша.
- Новая колонка в `backend/db.py` добавляется в базу сама (`add_missing_columns`). Переименование и удаление — нет.
- Код пользователя выполняется без песочницы. Любой новый маршрут API считай доступным с чужих сайтов,
  пока не закрыт пункт 1 плана.
- Интерфейс, комментарии и сообщения коммитов — на русском.
