# ДЗ 3. Наблюдаемость и алертинг checkout

Изменения стенда собраны в ветке `hw3` форка `sre-observability-lab`. [Pull request с кодом](https://github.com/KozlovNA/sre-observability-lab/pull/1)

## Запуск стенда

Из корня `sre-observability-lab` собираю образы и запускаю backend с зависимостями. После ответа `/healthz` поднимаю gateway и остальные сервисы.

```bash
docker compose build
docker compose up -d --no-build backend frontend
docker compose exec -T backend wget -qO- http://127.0.0.1:8081/healthz
docker compose up -d --no-build
```

Витрина доступна на `127.0.0.1:8080`, Grafana на `127.0.0.1:3000`, vmalert на `127.0.0.1:8880`, Mailpit на `127.0.0.1:8025`. Для настройки payment chaos вхожу как `admin` и открываю `/admin/` на витрине.

## Счетчик исходов заказа

Backend увеличивает `backend_checkout_attempts_total` один раз при завершении каждого `POST /api/orders`. Метка `result` имеет шесть фиксированных значений. Технические отказы оплаты объединены в `payment_service_unavailable`, а конкретную причину можно найти в логах payment. Отказ карты учитывается отдельно как `card_declined`. Идентификаторы запросов и заказов используются для поиска логов и трейсов.

## Проверка счетчика

Команды из корня `sre-observability-lab`.

```bash
docker compose exec -T backend wget -qO- http://127.0.0.1:8081/metrics \
  | grep '^backend_checkout_attempts_total'

docker compose logs --since=5m backend payment \
  | grep -E 'payment_bank_rejected|checkout failed: payment service degraded'
```

После пересборки одна покупка прошла успешно, и счетчик `paid` равнялся `1`. Для воспроизведения таймаута в админке payment нужно выставить `stage=bank`, `fail_kind=issuer_timeout`, `fail_rate=1` и `latency_ms=0`. Снял замер после добавления товара в корзину, затем еще раз после оформления заказа кнопкой "Купить".

| `result` | После добавления в корзину | После оформления заказа с таймаутом |
| --- | ---: | ---: |
| `card_declined` | 0 | 0 |
| `checkout_error` | 0 | 0 |
| `invalid_request` | 0 | 0 |
| `out_of_stock` | 0 | 0 |
| `paid` | 1 | 1 |
| `payment_service_unavailable` | 0 | 1 |

Счетчик увеличился только после оформления заказа. Один технический отказ дал `+1` к `payment_service_unavailable`.

## Логи успешной покупки

Проверка исходного стенда перед добавлением счетчика. Оба сервиса записали один `trace_id` и один `payment_id`.

```text
sre-payment  | {"time":"2026-11-22T06:48:37.210134558Z","level":"INFO","msg":"payment_approved","service":"payment","trace_id":"86cc7df02ba5a1e953f555cead5a6614","span_id":"30f2c58033c4e943","request_id":"unknown","payment_id":"pay_daca5368","order_ref":"req-3f13de4d708ff2d5251e14586b7f809a-1795330117193681974","amount_cents":79900}
sre-backend  | {"time":"2026-11-22T06:48:37.211153903Z","level":"INFO","msg":"checkout succeeded","service":"backend","trace_id":"86cc7df02ba5a1e953f555cead5a6614","span_id":"5d6039af8a6ae967","request_id":"3f13de4d708ff2d5251e14586b7f809a","payment_id":"pay_daca5368","total_cents":79900,"item_count":1}
```

## Логи таймаута оплаты

В payment зафиксирован `issuer_timeout` с `business_decline=false`. Backend получил `HTTP 504` от payment и записал техническую ошибку. Circuit breaker в момент запроса был `closed`.

Общий `trace_id` для поиска обоих событий в Grafana - `3e08b1e0362a2f415641fb88680adc84`. Запрос в backend также можно найти по `request_id` `f0dec71ede09d71f09e00dd13f2f4983`. В отдельном поле `request_id` сервиса payment записано `unknown`.

![Логи таймаута в VictoriaLogs с общим trace_id, ответами 504 и 402 и причиной issuer_timeout](evidence/payment-timeout-logs.png)

## Восстановление оплаты и отказ карты

После возврата `fail_rate` к `0` прошла еще одна покупка. `paid` вырос с `1` до `2`. Затем в админке payment выбрал `card_declined` на этапе `bank` и повторил покупку.

| Сигнал | До отказа карты | После отказа карты |
| --- | ---: | ---: |
| `card_declined` | 0 | 1 |
| `payment_service_unavailable` | 1 | 1 |
| `paid` | 2 | 2 |
| `backend_payment_circuit_breaker_state` | 0 (`closed`) | 0 (`closed`) |

В 12:22:49 по Москве payment записал `reason=card_declined` и `business_decline=true`, затем вернул backend `HTTP 200`. Backend записал `checkout failed: card declined` и вернул покупателю `HTTP 402`. Трейс этой покупки имеет ID `785b51f618c8e4d7701e2acba463705f`. В Tempo у `bank.authorize` видно `chaos: card_declined`.

![Рост счетчика card_declined с 0 до 1 в Grafana](evidence/card-declined-metric.png)

![Запись payment_bank_rejected с причиной card_declined и полем business_decline true](evidence/card-declined-log.png)

## Метрики логи и трейсы в Grafana

В Explore открываю VictoriaMetrics и выполняю `backend_checkout_attempts_total`. Через **Split** открываю рядом VictoriaLogs. Фильтр `trace_id:="785b51f618c8e4d7701e2acba463705f"` показывает записи обоих сервисов для отказа карты. Для таймаута использую тот же фильтр с ID `3e08b1e0362a2f415641fb88680adc84`.

Тот же ID можно вставить в TraceQL после выбора Tempo. В трейсе таймаута цепочка проходит через `checkout.process`, `payment.request` и `bank.authorize`. Последний span имеет статус `error` и сообщение `chaos: issuer_timeout`.

![Трейс таймаута оплаты в Tempo с причиной issuer_timeout в span bank.authorize](evidence/payment-timeout-trace.png)

Если известен только `request_id`, начинаю с поиска в VictoriaLogs по `request_id:="f0dec71ede09d71f09e00dd13f2f4983"`. В найденной записи backend беру `trace_id` и открываю по нему трейс в Tempo и записи обоих сервисов в VictoriaLogs.

Для успешных покупок и отказа карты приложены замеры метрик до и после запроса и записи Tempo и VictoriaLogs. В выгрузке также есть замер метрик во время шести отказов карт и лог успешной покупки при восстановлении. [Выгрузка наблюдений](evidence/checkout-observations.json)

## Алерт технического сбоя оплаты

`CheckoutPaymentsFailing` срабатывает, когда больше половины попыток за минуту заканчиваются техническим сбоем оплаты и за эту минуту было хотя бы три попытки. В числителе используется `payment_service_unavailable`, а в знаменателе все исходы checkout. Порог в три попытки отсекает единичные события. `for: 10s` требует, чтобы условие сохранялось при нескольких проверках vmalert подряд. Уровень `critical` соответствует деградации платежной зависимости.

После загрузки правила vmalert проверял его каждые пять секунд. При нуле попыток за минуту правило было в состоянии `inactive`, проверка прошла со статусом `ok`. [Состояние перед экспериментом](evidence/payment-alert-inactive-before.png)

При `issuer_timeout` прошли три попытки с ответом `HTTP 504` от payment. Четвертая попытка зафиксировала открытый circuit breaker. Alertmanager отправил `firing` в 13:38:02 и `resolved` в 13:39:05 по Москве. После этого vmalert показал `inactive`.

![CheckoutPaymentsFailing в состоянии firing](evidence/payment-alert-firing.png)

![CheckoutPaymentsFailing вернулся в inactive после сбоя](evidence/payment-alert-inactive-after.png)

## Алерты отсутствия покупок и массового отказа карт

`CheckoutZeroPurchases` имеет уровень `critical`. Он проверяет, что за две минуты было хотя бы три попытки оформления без единой успешной покупки. `invalid_request` исключен из числа попыток, чтобы ошибки ввода и запросы без входа не засчитывались как спрос. При `for: 0s` алерт срабатывает на первой проверке, которая подтверждает условие за полное двухминутное окно.

`CheckoutCardDeclinesHigh` имеет уровень `warning`. Условие требует, чтобы за две минуты доля `card_declined` была выше 70 процентов и было хотя бы пять отказов карт. `for: 30s` проверяет устойчивость всплеска. Обычный отказ отдельной карты не достигает порога.

Все три правила выполнились со статусом `ok`. При нуле попыток за две минуты все три остались в состоянии `inactive`. [Снимок правил в тихое время](evidence/checkout-alerts-quiet.json)

При повторе в 14:59 по Москве backend отклонил восемь запросов без действующей сессии с `HTTP 401`. Запрос `sum by (result) (increase(backend_checkout_attempts_total[2m]))` на 14:59:40 показал прирост `invalid_request` на 8 и нулевой прирост остальных исходов. Эти запросы не дошли до оплаты. Уведомлений checkout в этом интервале не было.

## Маршруты уведомлений

Alertmanager сопоставляет алерты checkout по `alertname` и `severity`. `group_by: ["alertname", "service"]` объединяет повторения одного правила по одному сервису. Смысл сигнала сохраняется в отдельных уведомлениях при разных именах правил.

| Правило | Симптом и порог | `for` | Уровень и маршрут |
| --- | --- | --- | --- |
| `CheckoutPaymentsFailing` | Больше 50 процентов технических отказов при трех или более попытках за минуту | `10s` | `critical`, `oncall-webhook` |
| `CheckoutZeroPurchases` | Ноль покупок при трех или более валидных попытках за две минуты | `0s` | `critical`, `oncall-webhook` |
| `CheckoutCardDeclinesHigh` | Больше 70 процентов отказов карт при пяти или более отказах за две минуты | `30s` | `warning`, `ticket-webhook` |

В локальном Mailpit адрес `oncall@example.com` представляет канал дежурного, а `ticket@example.com` представляет очередь тикетов. `amtool config routes test` проверил все три сопоставления на запущенном Alertmanager. [Результаты проверки маршрутов](evidence/checkout-routes.json)

## Проверка доставки и восстановления

На этапе `bank` выставил `card_declined` с долей отказов `1` и оформил шесть отдельных заказов. За двухминутное окно VictoriaMetrics показала шесть отказов карт, ноль успешных покупок и ноль технических отказов. Circuit breaker показал `0` (`closed`). `CheckoutZeroPurchases` перешел в `firing`, `CheckoutCardDeclinesHigh` прошел через [`pending`](evidence/checkout-alerts-pending.png) и тоже сработал. `CheckoutPaymentsFailing` остался `inactive`.

После возврата доли отказов к `0` в 15:06:45 по Москве прошла успешная покупка. Оба уведомления о восстановлении дошли до Mailpit.

| Правило | `firing` по Москве | `resolved` по Москве | Получатель в Mailpit |
| --- | --- | --- | --- |
| `CheckoutZeroPurchases` | 15:04:49 | 15:06:53 | `oncall@example.com` |
| `CheckoutCardDeclinesHigh` | 15:05:31 | 15:07:04 | `ticket@example.com` |

![CheckoutZeroPurchases и CheckoutCardDeclinesHigh в состоянии firing](evidence/checkout-alerts-firing.png)

К концу проверки все три правила были `inactive`.

![Все три правила checkout в состоянии inactive](evidence/checkout-alerts-inactive.png)

![Уведомления о восстановлении на oncall@example.com и ticket@example.com в Mailpit](evidence/checkout-alerts-mailpit.png)

## Короткий runbook

1. Открой группу `checkout` в vmalert и проверь имя правила, `severity` и состояние. В VictoriaMetrics выполни `sum by (result) (increase(backend_checkout_attempts_total[2m]))`, чтобы увидеть исходы заказов за последние две минуты.
2. Найди запись checkout в VictoriaLogs, возьми из нее `trace_id` и открой его в Tempo. Проверь `payment.request` и `bank.authorize`, затем сравни логи backend и payment с этим же `trace_id`.
3. При `critical` передай дежурному время, долю ошибок и `trace_id`. При `warning` по отказам карт заведи тикет платежной команде и приложи долю отказов, конкретную причину и состояние circuit breaker.
4. Для намеренного сбоя на локальном стенде верни `fail_rate` на `0`, проведи одну покупку и проверь `paid` и `resolved` в Mailpit. Во время разбора сохраняй данные и исходные пороги. Инъекцию ошибок проводи только на учебном стенде.

## Вывод

Сбой зависимости и отклоненная карта дают покупателю один и тот же `HTTP 402`. Счетчик, трейс и лог показывают разные причины. В эксперименте с `issuer_timeout` payment вернул `504`, а при отклоненной карте payment ответил `200` с `business_decline=true`. Шесть отказов карт оставили circuit breaker в состоянии `closed`.

Для SLI технической доступности оплаты беру долю `paid + card_declined` среди `paid + card_declined + payment_service_unavailable` за выбранное окно. Штатный отказ карты входит в числитель, поскольку платежная зависимость обработала обращение. Долю успешных покупок по `paid` измеряю отдельно, чтобы видеть влияние на продажи.
