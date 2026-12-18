"""Доменные ошибки с текстом для пользователя (E2E-05, E2E-09, E2E-15).

`UserError` отделяет то, что можно показать человеку, от технических подробностей:
`main.py` рендерит только `user_message`, а `str(exc)` пишет в лог. Наследники
`ValueError`/`LookupError` сохраняют совместимость с существующими `except`.

`FieldError` — ошибка валидации формы: форма перерисовывается с введёнными
значениями, а сообщение привязывается к конкретному полю.
"""
from __future__ import annotations


class UserError(ValueError):
    """Ошибка, текст которой безопасно показать пользователю.

    `status_code` — HTTP-статус страницы ошибки; `title` — заголовок страницы,
    если он отличается от общего «Не удалось выполнить действие».
    """

    status_code = 400
    title: str | None = None

    def __init__(self, user_message: str, *, details: str | None = None) -> None:
        super().__init__(user_message)
        self.user_message = user_message
        self.details = details

    def __str__(self) -> str:
        if self.details:
            return f"{self.user_message} ({self.details})"
        return self.user_message


class ConflictError(UserError):
    """Устаревшие данные: страница должна предложить обновить и повторить."""

    status_code = 409
    title = "Данные изменились"


class BadInputError(UserError):
    """Пользователь ввёл некорректное значение — 400 с понятным текстом."""

    status_code = 400


class NotFoundUserError(UserError, LookupError):
    """Объект не найден — 404 с понятным текстом."""

    status_code = 404
    title = "Не найдено"


class FieldError(Exception):
    """Ошибка валидации формы: поле + сообщение; форма перерисовывается.

    `field` — имя поля формы (`member_kcal`, `tools`, …) для подсветки;
    `anchor` — id блока, к которому прокручивать (например, `members`).
    P0-04: `field_errors` — сообщения для нескольких полей сразу (ключи
    `member_label:0`, `member_kcal:1`, …), `values` — сырые значения формы
    для перерисовки ввода при ошибке (маршруты `/start` и `/setup` ловят
    `FieldError` локально и отдают 400 с формой, а не общую страницу ошибок).
    """

    status_code = 400

    def __init__(self, user_message: str, *, field: str | None = None,
                 anchor: str | None = None, field_errors: dict[str, str] | None = None,
                 values: dict[str, object] | None = None) -> None:
        super().__init__(user_message)
        self.user_message = user_message
        self.field = field
        self.anchor = anchor
        self.field_errors: dict[str, str] = dict(field_errors or (
            {field: user_message} if field else {}
        ))
        self.values: dict[str, object] = dict(values or {})
