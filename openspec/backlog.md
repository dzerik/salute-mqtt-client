# Проверка совместимости

В 0.3.0 подключены модели `salute-c2c-spec[models]` 0.2.0. Сверка публикаций
конфигурации и состояний добавлена в `tests/hacs/test_protocol_snapshots.py`
моста. При обновлении контракта повторяйте её вместе с `tests/test_loopback.py`
на локальном Mosquitto.
