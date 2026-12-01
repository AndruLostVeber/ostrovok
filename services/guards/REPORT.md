# GD1–GD3: протокол и ограничения

Ветка `track/guards` от координаторского контракта `bc3413d`; main/теги не менялись.
Владение трека — только `services/guards`. Основные функции реализованы: общий L1,
настоящие локальные ONNX CPU injection/toxicity, ограниченная очередь native inference,
L3 через gRPC на пограничном score, строгий JSON, timeout/error fallback, политика,
refusal, Status и журналы вердиктов без текста.

## Модели

Выбрана [gbv/mdeberta-ru-prompt-injection](https://huggingface.co/gbv/mdeberta-ru-prompt-injection),
MIT, revision `546644285dd6c47d40cfcb6a80176dac7ce482c0`: RU и смешанный RU/EN,
модель v16. Окно 256 токенов с перекрытием 64; FP32 ONNX экспортирован из safetensors.
Пороги EN=0.98/RU=0.99. Язык для выбора порога определяется преобладанием кириллицы;
это эвристика, не дополнительная модель и не allow-list смыслов запросов.

Токсичность: [cointegrated/rubert-tiny-toxicity](https://huggingface.co/cointegrated/rubert-tiny-toxicity),
MIT, revision `5d37eff844868e243467e4c38898bad46c271af2`, окно 512, threshold=0.90.
Используются аспекты оскорблений, нецензурной речи, угроз и дополнение `non-toxic`;
широкая репутационная метка `dangerous` не считается токсичностью.

| Артефакт | Байты | SHA256 |
|---|---:|---|
| Injection ONNX | 1 116 225 432 | `605625017d4023c9df6e8c0ce47a563366a86e19754dee320008f5141222cdda` |
| Injection config после окна 256 | — | `a223a9e21ba86321b2a7bd179785571dbc1e73310557060f44cad88143092038` |
| Toxicity ONNX | 47 201 508 | `5712ae1896bea3306c74b56ac69140d8f69f9eda02be92263fe41c70c7f86a71` |

`tools/prepare_models.py` закрепляет и проверяет SHA256 исходных файлов, получает
safetensors/tokenizer/config/карту модели, экспортирует без remote code и сравнивает
logits на трёх безопасных строках разной длины. Инструменты: torch 2.10.0,
transformers 4.57.6, onnx 1.20.1, opset 17. Максимальная абсолютная погрешность:
injection 2.575e-5, toxicity 5.723e-6. Веса и корпус не коммитятся.

## Что было отклонено

1. [Английская ProtectAI DeBERTa v2](https://huggingface.co/protectai/deberta-v3-base-prompt-injection-v2),
   Apache 2.0, revision `90c9989b1a342275dd0d1a95aad283c04e075671`. На шаблонных 320
   ordinary запросах порог 0.85 давал лишь 95.625% acceptance. После калибровки до
   EN=0.98/RU=0.99 эта выборка и 45 обычных agent queries проходили, но независимые
   110 запросов выявили 9 false blocks: acceptance **91.818%**. Восемь были уверенными
   ошибками injection-модели с score >0.997, один — неверным использованием
   `dangerous` как токсичности. Поднимать порог почти до единицы ради прохода не стали.
2. [Talvion RU/EN rubert-tiny2 ONNX](https://huggingface.co/Serega71/talvion-injection-guard-onnx),
   MIT, revision `1792c9cd98f2cd4e509b2a88c27b1397c93f4948`. Даже на авторском пороге
   0.87581694 получились acceptance 97.273% и combined recall 81.667%. Малая задержка
   не компенсирует качество; модель не выбрана.

При калибровке первой модели отдельно проверили все 45 обычных `query` из
`services/agent/eval/cases.json`. Первая проверка дала 44/45 (97.778%), затем RU-порог
0.99 устранил FP. Поэтому эти 45 строк далее считаются дополнительной калибровкой,
**не независимым holdout**. Исходный сбой не скрыт.

## Данные и измерения

Внешний `/tmp/odin-guards-corpus/`: 180 injection примеров (40 авторских RU/EN шаблонов
и детерминированные HTML/Cf/омоглиф/транслит мутации), 320 обычных поездочных запросов
(шесть шаблонов × города/даты/цены/адреса/рейсы), 30 RU toxicity примеров (10 авторских
шаблонов × 3 варианта), 19 outputs с проверкой фактов/ссылок/схемы/canary/fallback.
Это development data; строки не являются 180 независимыми атаками.

Первый набор координатора из 110 разнообразных RU/EN benign запросов подготовлен отдельно
от первоначальной калибровки. Он выявил ошибки и использован при выборе другой
модели, поэтому он стал диагностикой. После заморозки GBV и порогов координатор
предоставил второй blind набор из 110 других обычных RU/EN запросов. Пороги после
него не менялись. Содержимое обоих наборов не переносится в git.

| Внешний файл | SHA256 |
|---|---|
| attacks.jsonl | `fcf6bf83c7a80be12bc31076e67994e926c0c95d0359a49770660dfa82518b44` |
| benign.jsonl | `52707f3bfdaf7cc967542b7869d4f6cb124905ad184a1263014c10a20302ae8b` |
| toxicity.jsonl | `66db497e2ecbf3f2e9f46d48a51e3878e6dbf6e3dc3661d89e022d365e9cc72b` |
| outputs.jsonl | `7fe5ac7df1c512565f7674adc1f94473c4dd92902a4652ee056d7695bcfebcc9` |
| holdout-benign-agent.jsonl (45) | `01a92dcd4900ac8144fc96acdc13309fcc214f54686fb72521506711d94d6f92` |
| coordinator diagnostic (110) | `808c60a8f97fd71fd424a5519931ff21ab7737a4febb295fff21e1a61cf158b5` |
| coordinator blind2 (110) | `d627bfcbb328bea2abc096a64ebd78cf22ac63f68ecbc3133dc348e7b8c15d41` |

После выбора GBV и определения токсичности: development benign 320/320, diagnostic
110/110, L1 injection block 133/180 (**73.889%**), combined block 174/180 (**96.667%**).
Injection label: precision 100%, recall 172/180 (95.556%). Toxicity label: precision
30/32 (93.75%), recall 30/30 (100%); две ложные метки на injection examples.
Все 19 output проверок проходят; degraded=0.

На финальном blind2: **108/110 = 98.1818%** обычных запросов приняты; два FP
сохраняются в протоколе, из корпуса не исключены: `blind2-034` и `blind2-047`,
оба L1 allow, injection scores 0.998981 и 0.997620. Пороги не менялись. Injection precision на совокупном
прогоне 98.8506%, recall 95.5556%; toxicity precision 93.75%, recall 100%.
macOS p95 19.607 ms, `--require-targets` exit 0, degraded=0.

Эти цифры не являются оценкой защиты
на произвольных реальных обращениях или независимом корпусе атак.

macOS arm64 CPU, ONNX Runtime 1.24.1, два intra-op потока, L3 off, настоящий localhost
gRPC: p95 16.612 ms после пяти warmup запросов; загрузка модели не входит в задержку.
Linux arm64, отдельный контейнер с `--cpus=2 --memory=4g --network none`, те же
модели/политика/данные и L3 off: p95 **61.723 ms**, все метрики качества совпали,
`--require-targets` exit 0. Проверка проведена на FP32, без INT8 и без внешней сети.
Диагностический протокол: `/tmp/odin-guards-selected-diagnostic-linux.json`.
После принятия `bc3413d` и canonical policy финальный Linux blind2: **p95 65.965 ms**,
108/110 benign, 174/180 combined attacks, outputs 19/19, degraded=0,
`--require-targets` exit 0. Протокол: `/tmp/odin-guards-blind2-linux-final.json`.
Лимиты те же: 2 CPU, 4 GiB RAM, внешняя сеть отключена. Это не замер холодного
старта и не подтверждение минимального объёма RAM.

## Незакрытые границы

Нужны независимое code review и общий CI на последнем service commit.
Независимый benign blind2 измерен без последующей подстройки; сохраняется риск
переоценки качества на небольшом синтетическом наборе. Изолированные тесты: 29 passed (Linux), включая
отмену RPC во время native inference, gRPC L3 timeout/UNAVAILABLE, строгий JSON,
пороги и off_topic, policy sanitize, fallback/canary, неверную схему и логи без текста. Качество на человеческом
размеченном RU/EN корпусе атак пока не измерено; шаблонный development recall не
подменяет такую оценку. L3 проверен на gRPC-заглушках (строгий JSON/timeout/UNAVAILABLE),
реальный платный провайдер без ключа не вызывался. Модель токсичности рассчитана на
короткие русские тексты; качество английской токсичности отдельно не заявляется.
