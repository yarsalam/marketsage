# MarketSage Adjustment Engine V6 — 6.0.0-alpha.1

نسخه ۶ یک لایه مستقل برای **اسکن کامل تاریخچه، فهرست‌سازی شواهد، ساخت صف بررسی انسانی و ثبت تصمیم‌های قابل ممیزی** است. این نسخه جایگزین V4/V5 نیست و هیچ فایل یا خروجی آن دو را overwrite نمی‌کند.

## تصمیم اصلی

V6 قرار نیست همه ابهام‌های اسناد تاریخی را حدس بزند. تمام تاریخچه فایل‌های ورودی را اسکن می‌کند، اعتبار ساختاری داده را خودکار کنترل می‌کند، PA/SC/Ledger را جدا نگه می‌دارد، سرنخ‌های هم‌زمانی را برای بررسی علامت می‌زند و تصمیم‌های انسانی را append-only و hash-chained نگهداری می‌کند.

**این بسته فعلاً موتور inventory/review است؛ adjusted OHLCV یا Total Return نمی‌سازد و production-approved نیست.**

## ساختار بسته

```text
marketsage_adjustment_engine_v6/
  __init__.py
  canonical.py
  audit.py
  decisions.py
  manual_events.py
  scanner.py
tools/
  marketsage_v6_scan.py
  record_v6_review_decision.py
  register_v6_manual_event.py
tests/
  test_v6_core.py
  TEST_RESULTS.txt
fixtures/
  foolad_pa_sc_regression_cases.json
docs/
  V6_ARCHITECTURE_FA.md
RELEASE_MANIFEST.json
```

## نصب در MarketSage

ZIP را در ریشه مخزن استخراج کن. این بسته نام پوشه‌های V4/V5 را تغییر نمی‌دهد:

```bash
cd ~/projects/marketsage
unzip -n ~/Downloads/marketsage_adjustment_engine_v6.zip -d ~/projects/marketsage
```

پیش از استخراج، اگر مقصدهای `marketsage_adjustment_engine_v6/`, `tools/marketsage_v6_scan.py`, `tools/record_v6_review_decision.py`, `tests/test_v6_core.py` یا `docs/V6_ARCHITECTURE_FA.md` از قبل وجود دارند، آن‌ها را بررسی و نسخه‌برداری کن؛ `unzip -n` فایل‌های موجود را جایگزین نمی‌کند.

## آزمون‌ها

از ریشه مخزن:

```bash
python3 -m unittest discover -s tests -p 'test_v6*.py' -v
```

این آزمون‌ها به کتابخانه استاندارد Python نیاز دارند؛ در نسخه فعلی ۲۱ آزمون واحد و سرتاسری اجرا می‌شوند و رفتارهای زیر را کنترل می‌کنند: پوشش کل فایل بدون سقف دلخواه، SC با `idn=0`، تاریخ مشترک بدون استنتاج اتصال، عدم اعتماد خودکار به `READY`، قرنطینه داده خراب، تکرار composite key، زنجیره هش تصمیم‌ها، تعارض دو تأیید انسانی، و حفظ رکورد Ledger با تاریخ خراب.

## اجرای full-history scan برای فولاد

```bash
python3 tools/marketsage_v6_scan.py \
  --symbol-dir "data/market-research/iran-equities/adjustment-evidence/foolad" \
  --symbol "فولاد" \
  --ins-code "46348559193224090" \
  --a0 "raw/tsetmc/foolad_raw_a0.csv" \
  --price-adjust-json "raw/tsetmc/foolad_price_adjust_raw.json" \
  --share-change-json "raw/tsetmc/foolad_share_change_raw.json" \
  --ledger "event-ledger.csv" \
  --daily-json "raw/tsetmc/foolad_closing_daily_20261118.json"
```

`--daily-json` اختیاری است. در alpha فعلی فقط شکل سطح اول و تعداد آرایه‌های آن inventory می‌شود؛ مبنای OHLCV در گزارش coverage، فایل A0 است.

هر اجرا خروجی تازه‌ای زیر این مسیر می‌سازد و خروجی قبلی را overwrite نمی‌کند:

```text
<symbol-dir>/engine-v6/runs/v6-full-history-<UTC run id>/
  scan_report.json
  event_candidates.csv
  review_queue.csv
  manifest.json
```

### معنی فایل‌ها

- `scan_report.json`: وضعیت کلی، پوشش A0، روش‌شناسی و همه candidateها.
- `event_candidates.csv`: همه مشاهدات PA/SC/Ledger و سرنخ‌های تاریخ مشترک.
- `review_queue.csv`: موارد نیازمند بررسی، conflict، کمبود شواهد یا quarantine.
- `manifest.json`: هش ورودی‌ها، هش کد اجراشده، Python، Git commit (اگر موجود باشد) و خلاصه اجرا. اگر هنوز فایل تصمیم وجود ندارد، `decision_chain_status=NOT_PRESENT_NO_PRIOR_DECISIONS` ثبت می‌شود؛ وجودنداشتن فایل به‌اشتباه «زنجیره تأییدشده» خوانده نمی‌شود.

**توجه:** `AUTO_VALIDATED` در ستون `source_validation_status` فقط به معنی اعتبار ساختاری رکورد است. `event_resolution_status` برای رکوردهای منبع معمولاً `REVIEW_REQUIRED` باقی می‌ماند تا واقعیت و نوع رویداد تأیید شود.

## ثبت تصمیم انسانی

ابتدا `subject_key` را از `event_candidates.csv` انتخاب کن. سپس تصمیم را با مدرک ثبت کن. نمونه زیر صرفاً قالب است؛ شناسه و سند واقعی را جایگزین کن:

```bash
python3 tools/record_v6_review_decision.py \
  --decisions "data/market-research/iran-equities/adjustment-evidence/foolad/engine-v6/decisions/decisions.jsonl" \
  --subject-key "PASTE_SUBJECT_KEY_HERE" \
  --decision-type "EVENT_CLASSIFICATION" \
  --outcome "MANUALLY_VERIFIED" \
  --actor "reviewer-id" \
  --rationale "نوع رویداد با آگهی و مصوبه بررسی شد" \
  --evidence-ref "evidence://DOCUMENT-ID/PAGE-1" \
  --payload-json '{"event_type":"capital_increase","event_subtype":"mixed"}'
```

برای حل یک تعارض قبلی، تصمیم جدید باید شناسه تصمیم‌های supersedeشده را صریحاً معرفی کند؛ مثلاً با تکرار `--resolves-decision-id`. هیچ تصمیم قبلی حذف نمی‌شود و سابقه حل تعارض در زنجیره هش باقی می‌ماند.

انواع تصمیم فعلی: `EVENT_CLASSIFICATION`, `SOURCE_LINK`, `LEGAL_DATE_MAPPING`, `PRICE_FACTOR`, `VOLUME_FACTOR`, `CASHFLOW`, `EVIDENCE_QUALITY`. این ابعاد مستقل‌اند؛ مثلاً تأیید عامل قیمت، طبقه‌بندی رویداد را تأیید نمی‌کند.

outcomeها: `MANUALLY_VERIFIED`, `REJECTED`, `CONFLICT`, `INSUFFICIENT_EVIDENCE`, `QUARANTINED`.

`MANUALLY_VERIFIED` بدون حداقل یک `--evidence-ref` رد می‌شود. تصمیم‌ها به فایل JSONL افزوده می‌شوند؛ ویرایش/حذف رکورد قبلی مجاز نیست. زنجیره هش در اجرای بعدی بررسی می‌شود. نسخه alpha برای یک writer در هر زمان طراحی شده است.

پس از ثبت تصمیم، scan را دوباره اجرا کن تا وضعیت آن در گزارش تازه منعکس شود.

## ثبت رویدادی که در PA/SC/Ledger وجود ندارد

برای رویدادهایی که فقط در سند، روزنامه یا آرشیو تاریخی پیدا شده‌اند، آن‌ها را بیرون از موتور نگه ندار. یک رکورد typed و append-only در دفتر رویدادهای دستی ثبت کن. مثال زیر صرفاً قالب است؛ شناسه‌ها و تاریخ را با سند واقعی جایگزین کن:

```bash
python3 tools/register_v6_manual_event.py \
  --manual-events "data/market-research/iran-equities/adjustment-evidence/foolad/engine-v6/manual-events/manual_events.jsonl" \
  --symbol "فولاد" \
  --ins-code "46348559193224090" \
  --event-type "CASH_DIVIDEND" \
  --actor "reviewer-id" \
  --rationale "رویداد از سند تاریخی بررسی‌شده ثبت شد" \
  --evidence-ref "archive://newspaper/issue-123/page-4" \
  --event-json '{"dates":[{"date_type":"AGM_APPROVAL","calendar":"JALALI","date_value":"1404/04/20","evidence_ref":"archive://agm/minutes-1404"},{"date_type":"EX_DATE","calendar":"GREGORIAN","date_value":"2025-07-12","evidence_ref":"tsetmc://daily/20250712"}],"facts":{"dps":{"value":55,"unit":"IRR_PER_SHARE"}}}'
```

ثبت رویداد دستی فقط وجود یک ادعا و ارجاع مدرک را در دفتر ثبت می‌کند؛ نوع رویداد، تاریخ حقوقی، عامل قیمت و جریان نقدی هنوز به تصمیم‌های جداگانه نیاز دارند. تاریخ جلالی با تقویم صریح ذخیره می‌شود و به‌صورت خودکار به تاریخ میلادی تبدیل نمی‌شود. پس از ثبت، scan را دوباره اجرا کن.

## قواعدی که V6 عمداً رعایت می‌کند

1. `SC.idn=0` مقدار خام معتبرِ قابل حفظ است، اما شناسه یکتا نیست؛ کلید ترکیبی و fingerprint استفاده می‌شود.
2. `PA`, `SC` و Ledger در inventory جدا هستند.
3. تطبیق `dEven` و تاریخ Ledger فقط سرنخ تاریخ است؛ اثبات یکسانی رویداد نیست.
4. `READY` در Ledger مجوز محاسبه/اعمال ضریب نیست.
5. SC-only به معنی افزایش سرمایه رایگان نیست.
6. PA عامل قیمت است؛ SC مبنای تعداد سهام/حجم است؛ این دو در قیمت ضرب نمی‌شوند.
7. تاریخ مجمع، مجوز، پذیره‌نویسی، استفاده از حق‌تقدم، ثبت قانونی، تعلق، ex-date، `dEven`، بازگشایی و پرداخت سود مستقل‌اند.
8. اختلاف شواهد به `CONFLICT` می‌رود، نه اینکه با اولویت دلخواه حذف شود.
9. هیچ تاریخ، تعداد رویداد یا آستانه اهمیت مالی برای اسکن حذف نمی‌شود.
10. خروجی‌های پذیرفته‌شده قبلی تغییر نمی‌کنند؛ هر run مسیر تازه دارد.

## جایگاه V4 و V5

- V4 همچنان موتور پژوهشی مستقل قبلی برای reconciliation و سری‌های تعدیل‌شده است؛ V6 آن را تغییر نمی‌دهد.
- V5 کنترل تخصصی PA/SC پنج رویداد ترکیبی فولاد است؛ fixture آن در این بسته فقط برای regression reference نگهداری شده و به SC-only تعمیم داده نمی‌شود.
- V6 نقش inventory، مدیریت evidence، صف بررسی و audit trail را اضافه می‌کند.

## محدودیت تولیدی

`production_approved=false`، `adjusted_ohlcv_generated=false` و `total_return_computed=false`. برای خروجی تولیدی، هنوز باید adapter اسناد، timeline حقوقی، حل رویدادهای فولاد، policyهای عامل قیمت/حجم و مدل مستقل جریان نقدی پیاده‌سازی و audit شوند.

جزئیات کامل معماری در `docs/V6_ARCHITECTURE_FA.md` آمده است. نتیجه آزمون‌های این بسته در `tests/TEST_RESULTS.txt` ثبت شده است.
