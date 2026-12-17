# Finance Tracker — متتبّع مصاريف شخصي

[English](README.en.md)

متتبّع مصاريف شخصي تستضيفه بنفسك: ملف Python واحد، بدون أي مكتبات خارجية،
واجهة عربية RTL للجوال، محمي بـPIN. رسالة البنك توصل من اختصار iOS على
جوالك إلى نسختك مباشرة — **بدون أي وسيط أو سيرفر طرف ثالث**، وبياناتك
ما تطلع من جهازك.

![معاينة](docs/preview.svg)

## الفكرة

- فترة مالية تبدأ يوم راتبك (قابل للإعداد)، مو أول الشهر.
- «أساسيات شهرية» تتولّد تلقائيًا كل فترة: راتب، إيجار، قسط، صدقة يومية…
  كلها من إعداداتك أنت، ما فيه أي أرقام مضمّنة بالكود.
- تصنيفات قابلة للتخصيص، رسم دائري، توقّع صرف نهاية الفترة، و«غير مصنّف»
  ينتظرك تصنّفه بنقرة.
- التحويل بين حساباتك وسداد البطاقة ما ينحسبان صرفًا مرتين، ورسائل
  المحافظ الوسيطة (مثل برق wallet) تُتجاهل تلقائيًا.

## التثبيت

المتطلبات: Python 3.10+ فقط.

```bash
git clone <repo-url> finance-tracker
cd finance-tracker
python3 server.py --init   # يطلب PIN ويولّد config.json بأسرار عشوائية
python3 server.py          # http://127.0.0.1:8107
```

غيّر المنفذ/الربط عند الحاجة: `PORT=9000 HOST=127.0.0.1 python3 server.py`.
للنشر على دومينك حطّه خلف HTTPS (Caddy/Nginx/Cloudflare Tunnel) —
لا تعرّضه مباشرة على الإنترنت بدون HTTPS.

مثال systemd (خدمة مستخدم):

```ini
[Unit]
Description=Finance Tracker
[Service]
WorkingDirectory=%h/finance-tracker
ExecStart=/usr/bin/python3 %h/finance-tracker/server.py
Restart=on-failure
[Install]
WantedBy=default.target
```

## الإعداد

كل شي شخصي في `config.json` (يُولّد مع `--init`، صلاحياته 600، ولا يُرفع
لأي repo أبدًا). شوف [`config.example.json`](config.example.json) للبنية،
أو عدّل من صفحة الإعدادات ⚙️ داخل التطبيق:

| المفتاح | المعنى |
|---|---|
| `pin_hash` | هاش PIN الدخول (يُغيّر من الإعدادات) |
| `salary_day` | يوم بداية فترة الراتب (1–28) |
| `categories` | قائمة التصنيفات |
| `basics` | الأساسيات الشهرية (راتب/إيجار/قسط…) |
| `sms_secret` | المفتاح السري لاختصار الرسائل |
| `ignore_patterns` | رسائل تُتجاهل (افتراضيًا محفظة برق) |
| `merchant_rules` | قواعد تصنيف إضافية `[regex, تصنيف]` |

`recurring` في الأساسيات: `period_start` (أول الفترة) · `period_end`
(آخرها) · `next_month_day` (يوم محدد بالشهر اللي بعده، مثل الإيجار) ·
`daily` (مبلغ يومي يُجمع) · `goal` (هدف عرض فقط).

بياناتك في `data.json` بجانب الكود — انسخها احتياطيًا بنفسك، هي ملف واحد.

## اختصار iOS: رسالة البنك → نسختك مباشرة

1. افتح التطبيق → ⚙️ الإعدادات → انسخ **المفتاح السري**.
2. على الآيفون: تطبيق **الاختصارات** → **الأتمتة** → **+** → **رسالة**
   (Message) → «يحتوي على» اكتب: **شراء** → فعّل «تشغيل فورًا» بدون تأكيد.
3. أضف إجراء **Get Contents of URL** (الحصول على محتويات URL):
   - URL: `https://your-domain.example/api/sms`
   - Method: **POST**
   - Headers: `X-API-Key` = المفتاح السري، و`Content-Type` = `application/json`
   - Request Body: **JSON**، حقل `text` = متغير **Shortcut Input**
     (نص الرسالة).
4. كرّر الأتمتة لكلمات ثانية عند الحاجة (مثل «حوالة» أو «إيداع») حسب
   صياغة بنكك.

الخادم يحلّل المبلغ والجهة ويصنّف تلقائيًا؛ غير الواضح يروح «غير مصنّف»
لتصنّفه بنقرة، والرسالة المكررة ما تتسجل مرتين، ورسائل المحافظ الوسيطة
تُتجاهل. تجربة سريعة:

```bash
curl -X POST https://your-domain.example/api/sms \
  -H "X-API-Key: YOUR_SECRET" -H "Content-Type: application/json" \
  -d '{"text":"شراء SAR 42.50 لدى Tamimi"}'
```

## استيراد Buddy

صدّر بياناتك من Buddy (CSV أو JSON) ثم:

```bash
python3 import_buddy.py buddy-export.csv          # معاينة فقط
python3 import_buddy.py buddy-export.csv --apply  # تنفيذ، مع منع التكرار
```

## الأمان

شوف [SECURITY.md](SECURITY.md). باختصار: `config.json` و`data.json`
ممنوع رفعها، HTTPS إلزامي عند النشر، والمفتاح السري يعامل ككلمة مرور.

## الرخصة

[MIT](LICENSE)
