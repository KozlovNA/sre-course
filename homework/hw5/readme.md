# ДЗ 4. Инцидент checkout

На отдельной локальной базе PostgreSQL 16 воспроизвел ошибку миграции. Временный `CHECK` запрещал уменьшать остаток товара 1. Витрина читала каталог, а покупка этого товара падала до оплаты. Покупка товара 3 прошла. Использовал backend и payment из `sre-observability-lab` на коммите `afb0e49`, с тестовой оплатой и без внешнего трафика.

Эксперимент ограничен 60 секундами, одной попыткой купить товар 1 под ограничением и одной контрольной покупкой. При первом отказе целевой покупки или любом неожиданном результате снимаем `CHECK`. При проблеме с откатом останавливаем изолированный стенд. После отката проверяем две покупки товара 1 и их появление в истории.

## Время и улики

10 декабря 2026 года, время Москвы. Начало в `22:03:52.788`, обнаружение в `22:03:52.924`, начало разбора в `22:03:52.926`, первая подтвержденная покупка после отката в `22:03:53.053`.

| Метрика | Расчет по одному прогону |
| --- | --- |
| MTTD | 136 мс от внесения сбоя до обнаружения |
| Время реакции | 2 мс от обнаружения до начала разбора |
| Время восстановления (MTTR) | 265 мс от внесения сбоя до подтвержденного восстановления |

От обнаружения до восстановления прошло 129 мс. Это время шагов локального скрипта по часам стенда. Время доставки алерта и реакции дежурного здесь не измерялось.

`checkout_error` вырос с 0 до 1, `payment_service_unavailable` остался 0. Лог с `trace_id` `f7c00d5f684e4cfd12718d46e3d955f9` содержит `inventory.reserve failed`, `SQLSTATE 23514` и имя ограничения. По `request_id` в базе нашел 0 заказов и 0 платежей для этой попытки. [Вывод прогона](evidence.txt)

## Повтор

Из корня `sre-course` с Go, Python 3 и PostgreSQL 16. Нужен локальный `~/sre-observability-lab` на `afb0e49`. База создается во временном каталоге, сервисы слушают только `127.0.0.1`. Скрипт создает тестовый заказ на одну единицу товара.

```bash
(
set -eu
lab=$HOME/sre-observability-lab
tmp=$(mktemp -d)
pg=/usr/lib/postgresql/16/bin
for service in backend payment; do
  (cd "$lab/$service" && go build -o "$tmp/$service" .)
done
"$pg/initdb" -D "$tmp/db" -A trust --no-locale -E UTF8 >/dev/null
"$pg/pg_ctl" -D "$tmp/db" -l "$tmp/postgres.log" -o "-h 127.0.0.1 -p 15432 -k $tmp" start
trap 'jobs -pr | xargs -r kill; "$pg/pg_ctl" -D "$tmp/db" -m fast stop' EXIT
export PGHOST="$tmp" PGPORT=15432 PGDATABASE=store
"$pg/createdb" store
psql -X -v ON_ERROR_STOP=1 -f "$lab/db/init.sql" >/dev/null
export DATABASE_URL='postgres://127.0.0.1:15432/store?sslmode=disable'
export OTLP_ENDPOINT=127.0.0.1:14318 PAYMENT_URL=http://127.0.0.1:18083
HTTP_ADDR=127.0.0.1:18083 "$tmp/payment" >"$tmp/payment.log" 2>&1 &
HTTP_ADDR=127.0.0.1:18081 "$tmp/backend" >"$tmp/backend.log" 2>&1 &
for port in 18081 18083; do
  curl -fsS --retry 5 --retry-connrefused --max-time 2 "http://127.0.0.1:$port/healthz"
  printf '\n'
done
export PGOPTIONS='-c lock_timeout=1500 -c statement_timeout=3000'
timeout 60s bash -eu <<'CHECK'
db() { psql -X -v ON_ERROR_STOP=1 "$@"; }
smoke() { python3 homework/hw5/checkout-smoke.py --port 18081 "$1"; }
restore() { db -qc 'ALTER TABLE products DROP CONSTRAINT IF EXISTS hw4_stock_floor'; }
smoke 1
stock=$(db -Atc 'SELECT stock FROM products WHERE id=1')
test "$stock" -gt 3
trap restore EXIT
trap 'exit 124' TERM
db -qc "ALTER TABLE products ADD CONSTRAINT hw4_stock_floor CHECK (id <> 1 OR stock >= $stock)"
smoke 3
code=0
result=$(smoke 1 2>&1) || code=$?
printf '%s\n' "$result"
test "$code" -eq 1
[[ $result == '/api/orders: HTTP 500, request_id='* ]]
restore
trap - EXIT
smoke 1
smoke 1
CHECK
printf 'Логи в %s\n' "$tmp"
)
```

Для поиска причины найди `request_id` из HTTP 500 в `backend.log`. В штатном стенде с gateway проверка запускается командой `python3 homework/hw5/checkout-smoke.py 1`. [Постмортем](../../postmortem/2026-12-10-checkout-stock.md)
