# SIM-006 · Управление симулятором

Интерфейс работает только с синтетическими данными. Для обычной работы достаточно окна Chromium. Запуск выполняет администратор демонстрационного стенда или локальный launcher System.

## Запуск в Windows

Нужны Python 3.12+, uv и локальный Simulator с SIM-006. Используйте уже подготовленные System источники или отдельный тестовый стенд. Не запускайте reset для открытия интерфейса. Для первого запуска установите Chromium из доверенного окружения.

```powershell
uv run --no-project --with playwright==1.66.1 python -m playwright install chromium
```

Перейдите в корень Simulator. Для существующего проекта подставьте проверенный порт API на 127.0.0.1 вместо 49152 и путь к его файлу admin вне репозиториев. Не передавайте содержимое файла в аргументах. Для unified с аналитическим набором Quick или Showcase выполните

```powershell
uv run --offline --no-project --with playwright==1.66.1 python -I -B scripts/management.py --port 49152 --admin-file C:/Demo/private/admin --source dataverse --source jira --stock sys016/warehouse/all --stock sys016/crm/all
```

Для обычного unified уберите последний аргумент вместе с `--stock` для CRM. Для одиночного Jira или Dynamics замените обе пары `--source` одной парой `--source west`. Тип читается из регистрации. Указывайте только существующие разделы. По умолчанию выбран запуск sys012. Для другого используйте `--run NAME`. Без `--stock` доступен только операционный набор SIM. На старом образе SIM-005 можно проверить заявки без `--stock`. Для аналитики нужен новый образ.

Адрес `http://127.0.0.1:8080/` действует только в открытом окне. Playwright перехватывает все запросы этого контекста и обслуживает HTML, CSS, JS и POST /command в памяти. Дополнительного HTTP-сервера нет. Остальные адреса блокируются. Закройте окно после показа. Используйте доверенный локальный компьютер, не предоставляйте удалённый доступ к браузеру. Пользователь с доступом к окну получает разрешённые функции администрирования.

## Работа

- В «Обзоре» проверьте источники. «Обновить» повторно запрашивает данные. Снимки разных источников читаются независимо. Время внешней записи может быть синтетическим. Время попытки отражает наблюдение симулятора.
- В «Сценариях» показаны текущие наборы и каталог. Откройте шаблон или «Новая заявка», выберите экземпляр, клиента, классификацию, ICCID и тариф каждой строки. Подтвердите отправку. Шаблоны соответствуют входам SYS-019-02. Результат зависит от состояния карт и политики Automation. Для частичного результата на свежих картах сначала задайте в «Сбоях» один отказ активации карты с окончанием 0029. Он действует на следующую соответствующую операцию во всём запуске.
- В «Заявках» выберите источник и откройте номер. Для исправления ACT-106 без возврата TelOps выберите «Изменить заявку» и «Исправление». Изменение создаёт версию того же внешнего ID. Принятый процесс остаётся неизменным. При потере ответа повторяйте отправку в том же диалоге. После закрытия сначала найдите запись по ID. При конфликте обновите данные.
- «SIM-карты» разделяет операционные проверки допуска и отдельные наблюдения склада и CRM. Поиск по ICCID или row-ID для аналитики, по ICCID или клиенту для операций. Нажмите на допуск для переключения или на складской ICCID для события с проверкой версии. Событие меняет только выбранный синтетический источник. Авторитетную проекцию определяет TelOps по BS-003. «Организации» и «Тарифы» показывают справочники и выборку по провайдерам.
- В «Сбоях» выберите источник, операцию, тип и число попыток. Подтверждение заменяет очередь выбранной операции или раздела. «Восстановить» очищает её. Проверьте новые попытки на экране «Эффекты». Потеря ответа может следовать за успешной записью. Счётчик свыше одного показывает повторные эффекты на ICCID для операции, без вывода о причине. Просматривайте также ID операций, статусы, HTTP, квитанции и фактические ответы по SIM.
- Создание наборов, сброс, удаление, повторное авторитетное наблюдение и загрузка истории здесь недоступны. Инициализацией и проверкой владения при сбросе управляет System. Решения и выполнение остаются в TelOps. AI-013 и SIM-007 не требуются.

## Integration and verification

System can add a launcher action after verifying project ownership, component pins, health and the loopback binding. Resolve the Simulator checkout and trusted Python runtime, use the port from that project's `docker compose port simulator 8080`, pass the private admin file path next to its environment file and registered names as separate arguments as above. Keep the process attached to the window. Never relay credentials through a URL or browser storage. Stop the console before restarting or replacing the deployment. No System files or service configuration need editing to run it separately.

The Python bridge uses a direct IPv4 loopback connection with the existing admin role, fixed paths and no redirects. Only operator-selected runs and partitions are reachable. Source evidence excludes configuration credentials and cursors. The additive admin POST `/v1/{run}/stock/{source}/{scope}/browse` accepts optional offset and search, returns 100 current rows at most, scope revision, cut, system, total and queued failures. It does not consume faults or issue collector cursors. Existing edit, eligibility, fault, catalog and evidence APIs retain their semantics. Refresh loads full request histories, so use demonstration-sized sources.

Reviewed SIM-001–005, System SYS-017–019-03 through b1c1320 and merged SYS-019-04 PR 42, AI-010–012 through 5e54f6c, BS-001 r4, BS-002/003 r1 and contracts-v1.2.0 (tag d42d36330d42fca8394cca753aa8c3ab988c343d). This is a technical presentation change.

Run the disposable browser test from the Simulator root with Docker Desktop and Chromium installed. It prints a temporary screenshot directory and removes its unique Compose project.

```powershell
uv run --offline --no-project --with playwright==1.66.1 python -I -B -X utf8 tests/management_browser.py
```
