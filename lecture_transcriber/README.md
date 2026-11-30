# مُفرِّغ المحاضرات الذكي — Lecture Transcriber

[![Complete Markdown](https://img.shields.io/badge/Output-Complete%20Markdown-8B5CF6)](#structured-markdown-output)

أداة خفيفة وفائقة الاعتمادية لتحميل وتفريغ المحاضرات الصوتية والمرئية من **YouTube** و **Google Drive** و **Microsoft SharePoint / Stream** (فيديوهات، قوائم تشغيل، ملفات، ومجلدات) إلى ملفات **Markdown** عربية دقيقة باستخدام **Gemini AI**، مع دعم كامل للاستئناف التلقائي عند انقطاع الإنترنت.

Lightweight, zero-bloat local Web UI & CLI app for downloading and verbatim-transcribing Arabic/academic lectures from **YouTube**, **Google Drive**, and **Microsoft SharePoint / Stream** using **Gemini AI**, built for slow or unstable internet connections.

---

## المميزات الرئيسية / Key Features

- **خفيف وسريع جداً**: خادم ويب محلي مدمج باستخدام مكتبة Python القياسية فقط (`ThreadingHTTPServer`) بدون Flask أو Electron. يبدأ في أقل من 0.2 ثانية ويعمل بواجهة عربية كاملة بدون الحاجة لملفات CDN خارجية.
- **مقاوم لانقطاع الإنترنت**: يكتشف انقطاع الاتصال تلقائياً، ينتظر عودة الإنترنت دون إفشال المهام، ويستأنف التحميل من نفس البايت (`HTTP Range` / `.part`) تلقائياً حتى بعد إغلاق البرنامج.
- **دعم شامل للمصادر / Supported Sources**:
  - **YouTube**: الفيديوهات الفردية وShorts والبث المباشر وقوائم التشغيل الكاملة (Playlists).
  - **Google Drive**: الملفات الفردية بأي حجم (مع تجاوز تحذير الفحص تلقائياً) والمجلدات الكاملة.
  - **Microsoft SharePoint / Stream**: روابط المشاركة العامة (`/:v:/g/...`) مع دعم البث الصوتي التكيّفي الموفّر في وضع `Eco`، بالإضافة إلى روابط `stream.aspx` الخاصة عبر ملف `cookies.txt` الاختياري في الإعدادات.
- **تفريغ عربي دقيق**: تقسيم تلقائي للصوت الطويل مع ضبط التوقيتات المستمرة `[MM:SS]`، الحفاظ على المصطلحات الإنجليزية ومعادلات LaTeX مع عارض LaTeX مدمج يعمل بدون إنترنت، وتنظيف تلقائي لحلقات التكرار (Hallucination loops).
- **أوضاع المهام الموحّدة في SQLite وجودة الفيديو (`task_mode` & `video_quality`)**:
  - `transcribe`: تفريغ صوتي فقط بأقل استهلاك للبيانات.
  - `transcribe_video`: تحميل ملف الفيديو MP4 مرة واحدة ثم استخراج الصوت محلياً للتفريغ (بدون تحميل مزدوج).
  - `video_only`: تحميل ملف الفيديو MP4 فقط داخل `<Course>/Videos/` مع دعم الإيقاف والاستئناف.
  - **جودة الفيديو (`video_quality`)**: خيارات مستقلة (`480p` / `720p` / `best`) لمهام الفيديو والتحميل عند الطلب.
- **أوضاع توفير البيانات وحفظ الصوت (Bandwidth Saver & Keep Audio)**:
  - `eco` *(الافتراضي — توفير أقصى)*: يفضّل البث الصوتي الخفيف فقط على YouTube وSharePoint، ويجلب النسخ الموفّرة من Google Drive عند توفرها، ويرفع الصوت النقي مباشرةً إلى Gemini بدون إعادة ترميز عند تطابق الشروط، أو يحوّله إلى MP3 خفيف `32k` (~14MB/ساعة).
  - `balanced` *(متوازن)*: يختار جودة صوت أعلى (`64k`) مع بقاء الصوت أولاً والبديل المرئي الطارئ في النهاية فقط.
  - `strict_audio` *(صوت فقط صارم)*: يرفض أي تحميل فيديو تلقائي نهائياً.
  - **الاحتفاظ بملفات الصوت (`keep_audio`)**: خيار لحفظ نسخة MP3 خفيفة من المحاضرة داخل `<Course>/audio/<Title>.mp3` بجانب التفريغ.

---

## 📂 Structured Markdown Output

تُحفظ جميع التفريغات تلقائياً على جهازك فور انتهاء كل محاضرة:

```text
Transcripts/
└── Embedded_Systems/
    ├── 000_Complete_Embedded_Systems.md   # Single combined course transcript with TOC (الملف الشامل للمادة)
    ├── _Summary_Report.md                 # تقرير الملخص وحالة المحاضرات
    ├── 001_Lecture_01.md                  # تفريغ المحاضرة الفردية مع الطوابع الزمنية [MM:SS]
    ├── Videos/                            # ملفات الفيديو MP4 المحفوظة عند الطلب أو بوضع الفيديو
    └── audio/                             # نسخ MP3 الخفيفة (اختياري عند تفعيل keep_audio)
```

---

## التشغيل السريع / Quick Start

### 1. المتطلبات / Prerequisites
- **Python 3.10+**
- **FFmpeg** (مثبّت ومضاف إلى `PATH`)
- **Gemini API Key** (يمكنك إدخاله من زر «الإعدادات» داخل الواجهة أو عبر متغير البيئة `GEMINI_API_KEY`)

### 2. التثبيت / Installation
```bash
cd lecture_transcriber
pip install -r requirements.txt
```

### 3. تشغيل الواجهة الرسومية (Web UI)
- **على ويندوز (بنقرة مزدوجة)**: اضغط مرتين على `Launch_Transcriber.bat`
- **أو من الطرفية**:
```bash
python run.py
```
سيفتح المتصفح تلقائياً على `http://127.0.0.1:8765`.

خيارات إضافية لخادم الويب:
```bash
python run.py --port 8765 --host 127.0.0.1 --no-browser
```

---

## التشغيل من سطر الأوامر (Headless CLI)

يمكنك التفريغ مباشرة من الطرفية مع شريط تقدم حي:

```bash
# تمرير روابط مباشرة (YouTube / Google Drive / SharePoint)
python run.py --cli --course "علوم القرآن" --urls "https://youtu.be/VIDEO1" "https://drive.google.com/file/d/FILE_ID/view" "https://org-my.sharepoint.com/:v:/g/personal/..."

# أو قراءة الروابط من ملف نصي (رابط في كل سطر)
python run.py --cli --course "علوم القرآن" --file links.txt

# أو استدعاء وحدة CLI مباشرة مع وضع التوفير وحفظ ملفات الصوت
python -m lecture_transcriber.cli --course "اسم المادة" --file links.txt --mode eco --keep-audio --output "C:\Path\To\Transcripts"
```

عرض جميع الخيارات:
```bash
python run.py --help
python -m lecture_transcriber.cli --help
```

---

## واجهة برمجة التطبيقات المحلية / Local REST & SSE API

| Method | Endpoint | الوصف / Description |
|---|---|---|
| `GET` | `/` | واجهة الويب العربية (Single-file HTML) |
| `GET` | `/api/state` | الحالة الكاملة (الإعدادات مع إخفاء المفتاح، `cookies_file`، `video_quality`، المواد، المهام، حالة الإنترنت وFFmpeg) |
| `POST` | `/api/enqueue` | إضافة روابط جديدة `{ "course_name": "...", "urls_text": "...", "task_mode": "transcribe\|transcribe_video\|video_only" }` |
| `POST` | `/api/jobs/<id>/pause` | إيقاف مهمة مؤقتاً مع حفظ ملف التحميل الجزئي |
| `POST` | `/api/jobs/<id>/resume` | استئناف مهمة متوقفة |
| `POST` | `/api/jobs/<id>/retry` | إعادة محاولة مهمة فاشلة أو ملغاة |
| `POST` | `/api/jobs/<id>/cancel` | إلغاء مهمة وتنظيف ملفاتها المؤقتة |
| `DELETE` | `/api/jobs/<id>` | حذف مهمة من القائمة |
| `POST` | `/api/pause_all` | إيقاف جميع المهام النشطة مؤقتاً |
| `POST` | `/api/resume_all` | استئناف جميع المهام المتوقفة |
| `GET` | `/api/jobs/<id>/transcript` | جلب نص التفريغ Markdown للمعاينة والنسخ |
| `GET` | `/api/courses/<id>/complete` | جلب الملف الشامل المجمّع للمادة (`000_Complete_<Course>.md`) |
| `POST` | `/api/jobs/<id>/download_video` | تحميل فيديو MP4 للمحاضرة عند الطلب أو فتح مجلد `Videos` |
| `POST` | `/api/settings` | تحديث الإعدادات (`download_mode`، `video_quality`، `keep_audio`، `cookies_file`، API Key، مجلد الحفظ، عدد العمال، الجودة، البروكسي) |
| `POST` | `/api/open_folder` | فتح مجلد التفريغات أو مجلد `Videos` في Windows Explorer |
| `GET` | `/api/events` | بث مباشر (Server-Sent Events) للتقدم والسرعة وحالة الشبكة |

---

## استكشاف الأخطاء / Troubleshooting

1. **ظهور تحذير `FFmpeg غير مثبت`**:
   - ثبّت FFmpeg عبر `winget install Gyan.FFmpeg` ثم أعد فتح نافذة الطرفية أو البرنامج.
2. **ملف Google Drive يرفض التحميل (ملف خاص)**:
   - تأكد أن إعدادات مشاركة الملف أو المجلد في Google Drive مضبوطة على **Anyone with the link (Viewer)**.
3. **رابط Microsoft SharePoint / Stream يتطلب تسجيل الدخول (`stream.aspx`)**:
   - الروابط العامة (`/:v:/g/...`) تعمل مباشرةً بدون إعداد إضافي؛ أما الروابط الخاصة بالمؤسسة فتتطلب تصدير ملف الكوكيز بصيغة Netscape (`cookies.txt`) وتحديد مساره من **الإعدادات** (`ملف الكوكيز cookies.txt`).
4. **بطء أو انقطاع الإنترنت أثناء التحميل أو التفريغ**:
   - لا تغلق التطبيق أو أغلقْه بأمان؛ التطبيق يحفظ ملفات `.part` وحالة المهام في `data/state.db` ويستأنف تلقائياً عند عودة الاتصال أو عند التشغيل التالي.
5. **خطأ `429` أو انتهاء حصة Gemini**:
   - ينتقل المحرك تلقائياً بين النماذج البديلة المهيأة في الإعدادات مع تراجع زمني ذكي (backoff). يمكنك أيضاً تقليل «عدد التفريغات المتزامنة» من الإعدادات إلى `1`.
