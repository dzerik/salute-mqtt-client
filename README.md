# salute-mqtt-client

Партнёрский MQTT-клиент для публикации устройств в Салют и получения команд. Пользователи библиотеки — MQTT-SberGate.

Полный список устройств при публикации конфигурации обязателен. События кнопок одноразовые.

Проект 2 из 7 в плане выделения библиотек. Пока подготовлены структура пакета
`salute_mqtt_client`, проверка установки и предложение OpenSpec. Реализация запланирована.

## План работ

- [Цель и границы](openspec/changes/extract-partner-mqtt/proposal.md)
- [Устройство библиотеки и переход](openspec/changes/extract-partner-mqtt/design.md)
- [Требования и сценарии](openspec/changes/extract-partner-mqtt/specs/)
- [Задачи и критерии завершения](openspec/changes/extract-partner-mqtt/tasks.md)

## Локальная проверка

Для разработки используем Python 3.13 и uv. Нижняя граница Python 3.13
запланирована для совместимости с потребителями. Для OpenSpec нужны Node.js
и npm. Запускайте команды из корня проекта.

```bash
uv sync --locked --python 3.13
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
./scripts/openspec.sh status --change extract-partner-mqtt
./scripts/openspec.sh validate --all --strict
```

Во время работы отмечайте в `tasks.md` только проверенные задачи. После
переноса и проверки совместимости архивируйте изменение через OpenSpec.
