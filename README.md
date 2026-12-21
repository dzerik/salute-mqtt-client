# salute-mqtt-client

Асинхронный клиент партнёрского MQTT для Салюта. Дистрибутив 0.3.1 требует
Python 3.13+, aiomqtt 2.x и `salute-c2c-spec[models]` 0.2.1 с Pydantic 2.x. Включён в MQTT-SberGate для HACS.

Для локальной разработки расположите `salute-c2c-spec` в соседнем каталоге.
В поставке HACS клиент использует общие модели самого моста.

## Сессия

Передайте в `MqttClientService` параметры `SberMqttCredentials`, обратные вызовы
`MqttServiceHooks`, интервалы переподключения и кортеж `subscriptions`.
Проверка TLS включена по умолчанию. Для собственной цепочки доверия передайте
`trusted_certificate`. Для предварительной проверки доступности вызовите
`await session.async_connect(10)`. Метод `run()` использует это же соединение.
Запускайте один экземпляр `run()` на сессию. После восстановления подписок
вызывается `on_connected`. Для завершения вызовите `await session.stop()`
и дождитесь задачи `run()`.

## Публикация и ответы

Перед публикацией клиент проверяет устройства и состояния по моделям C2C.
Ошибка формата состояния вызывает `ValueError` до отправки. Для FLOAT
передавайте JSON-число. Валидатор сохраняет исходные поля при сериализации.

`Snapshot(devices, expected, ready=True, hub=hub)` принимает описания
и независимый список ожидаемых ID без хаба. При ошибке `encode()` выбрасывает
`ConfigBlocked` до отправки. Отправьте готовый снимок через
`await session.publish_config(root_topic, snapshot)`. Для удаления последнего
устройства нужны пустые списки и явный `clear=True`. В Bridge это действие
связано с удалением через панель и настройки. Для одноразовых событий передайте
`State(..., event=True)`. Повторная публикация с `restore=True` их пропускает.

`execute_commands(payload, execute)` разделяет принятые и отклонённые команды,
сохраняет входной `request_id` и возвращает результат адаптеру. Только принятые
команды участвуют в подтверждении состояния. Ошибка доставки и отказ исполнителя
обрабатываются отдельно. `session.replies.request(send, timeout=...)` применяется
только при наличии явного ID в протоколе. Передайте этот ID при отправке и вызовите
`session.replies.resolve(key, response)` из обработчика ответа. При разрыве
сессии ожидания завершаются с `ConnectionError`. Для сообщений Салюта без ID
Bridge сохраняет проверку активности через запросы статуса и конфигурации.

Диагностика Bridge сверяет описания со справочником категорий и значений.
В `tests/hacs/test_protocol_snapshots.py` мост и клиент формируют одинаковые
сообщения для хаба, реле и датчика температуры. Для локального теста TLS и восстановления сессии
нужны `mosquitto` и `openssl` в PATH. Без них pytest пропустит тест брокера.

## Сборка и обновление HACS

Сначала установите в Bridge справочник из wheel через проект маппера. Совместимость проверяется по версии в `_salute_c2c_spec/WHEEL.json`. Модуль `_models.py` в интеграции связывает клиент с теми же моделями, которые использует мост. Остальные файлы поставляются из wheel без переписывания импортов.

Выполните из корня библиотеки. Вторая команда синхронизации проверяет
содержимое поставки без записи файлов.

```bash
uv sync --locked
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv build --wheel
uv run python scripts/sync_integration.py dist/salute_mqtt_client-0.3.1-py3-none-any.whl ../MQTT-SberGate
uv run python scripts/sync_integration.py dist/salute_mqtt_client-0.3.1-py3-none-any.whl ../MQTT-SberGate --check
./scripts/openspec.sh validate --all --strict
```

Спецификации находятся в [OpenSpec](openspec/).
