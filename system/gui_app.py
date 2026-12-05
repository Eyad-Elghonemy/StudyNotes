"""
واجهة رسومية لنظام تسجيل وتفريغ وتحويل محاضرات/جلسات لنوتس.

تشغيل: python gui_app.py

--------------------------------------------------------------------------
ملاحظة عن العربي/الإنجليزي المختلط:
--------------------------------------------------------------------------
Tk على ويندوز بيستخدم محرك النصوص بتاع الويندوز نفسه (Uniscribe/DirectWrite)
لرسم أي نص في widget عادي (Button, Label, LabelFrame, Checkbutton,
messagebox...)، وده بيعمل shaping (وصل حروف العربي) وbidi reordering
(ترتيب عربي/إنجليزي/أرقام) صح تلقائيًا من غير أي تدخل يدوي. أي محاولة
لعمل reshape/bidi يدوي (زي arabic_reshaper + python-bidi) على نص هيتحط
في widget من دول بتبوظه، لأنها بتعالج نص هيتعالج تاني مرة من جوه Tk
نفسه، فبيطلع مقلوب بالكامل.

الاستثناء الوحيد اللي فعلاً محتاج معالجة يدوية هو الـ Text widget (سجل
الأحداث تحت) لأنه بيتعامل مع النص كـ"سطر خام" بترتيب الكتابة (insertion
order) من غير تفسير bidi للفقرة ككل، فبيخلط ترتيب "[timestamp] رسالة"
لو كان فيها عربي وإنجليزي مع بعض - فده اللي فضل يستخدم python-bidi هنا
بس، زي ما كان في النسخة الأصلية.
"""

import os
import re
import queue
import threading
import time
import traceback
import tkinter as tk
from tkinter import font as tkfont
from datetime import datetime
from tkinter import filedialog, messagebox, scrolledtext, ttk

import numpy as np
import soundcard as sc
import soundfile as sf
from dotenv import load_dotenv

import arabic_reshaper
from bidi.algorithm import get_display
import markdown as md_lib
from pygments.formatters import HtmlFormatter
from tkinterweb import HtmlFrame

from math_render import render_math_to_html_images

# لازم نستورد state_manager الأول عشان يحسب BASE_DIR (مكان بيانات اليوزر:
# AppData وقت الـ exe، أو فولدر السكريبت وقت التطوير) - وبعدين نحمّل .env
# من جوه المكان ده بالظبط. الترتيب القديم (load_dotenv قبل الاستيراد) كان
# لازم لأن BASE_DIR كان بيتقرا من .env نفسه؛ دلوقتي BASE_DIR مبقاش محتاج
# .env خالص، فالترتيب اتعكس عشان .env يتحمّل من مكانه الصح من غير أي
# مشكلة "البيضة والفرخة".
from state_manager import (
    BASE_DIR,
    RECORD_FOLDER,
    TRANSCRIPT_FOLDER,
    MARKDOWN_FOLDER,
    list_existing_lectures,
    list_lecture_chunks,
    pending_summary,
    load_state,
    save_state,
    safe_name,
    is_reserved_lecture_name,
    compress_to_opus,
    ffmpeg_available,
    delete_lecture_data,
    delete_specific_files,
    delete_lecture_completely,
    rename_lecture,
    RenameError,
    check_disk_space_mb,
    LOW_DISK_WARNING_MB,
    audio_duration_minutes_safe,
)

load_dotenv(BASE_DIR / ".env")
import process_lecture
import evaluation
import updater
import pdf_export

APP_VERSION = "1.8.4"

SAMPLE_RATE = 16000
CHUNK_MINUTES = 30
LONG_RECORDING_REMINDER_MINUTES = 120  # تنبيه (مش إيقاف) كل ساعتين تسجيل مستمر

_PART_NUM_RE = re.compile(r"__Part (\d+)\.", re.IGNORECASE)


def _next_part_number(lecture: str) -> int:
    """
    بيدوّر على أعلى رقم "Part N" موجود بالفعل لملفات المحاضرة دي (بأي
    صيغة: flac/opus/wav) ويرجع الرقم اللي بعده، عشان الترقيم يكمل تسلسلي
    حتى لو المستخدم قفل البرنامج وسجل تاني بعدين.

    من غير فحص state["transcribed_files"] تحت: لو كل أجزاء محاضرة
    اتفرّغت وبعدين اتمسحت من القرص (خيار "امسح الصوت بعد التفريغ")،
    وبعدين المستخدم رجع سجّل على نفس المحاضرة تاني، الترقيم كان بيبدأ
    من "Part 01" تاني من هنا (نسخة منفصلة عن record_session.py كانت
    ناقصة نفس الحماية دي) - ولو الجزء الجديد اتضغط لـ Opus قبل ما
    يتفرّغ (بيبقى اسمه مطابق حرفيًا لاسم الجزء القديم اللي اتمسح)،
    process_lecture.py كان بيفتكر إنه "اتفرّغ قبل كده" ويتجاهله بصمت -
    فقدان بيانات من غير أي تحذير (BUG-01 في التقرير الجنائي).
    """
    # مش بنستخدم RECORD_FOLDER.glob() هنا عمدًا: اسم المحاضرة ممكن يحتوي
    # على [ أو ] (مسموحين في safe_name()، مش رموز ممنوعة في أسماء ملفات
    # ويندوز)، وpathlib.Path.glob() بتفسّر [...] كـ character-class
    # matching (زي RegEx) مش كنص حرفي - فملفات محاضرة زي "AI [Transformers]"
    # كانت "تختفي" من الفحص خالص (BUG-04 في التقرير الجنائي). المقارنة
    # الحرفية (startswith/endswith) مش بتفسّر أي حرف فيها كـ pattern.
    highest = 0
    prefix = f"{lecture}__Part "
    if RECORD_FOLDER.exists():
        for p in RECORD_FOLDER.iterdir():
            if not (p.is_file() and p.name.startswith(prefix)):
                continue
            if p.suffix.lower() not in (".opus", ".flac", ".wav"):
                continue
            m = _PART_NUM_RE.search(p.name)
            if m:
                highest = max(highest, int(m.group(1)))

    try:
        state = load_state(lecture)
        for name in state.get("transcribed_files", []):
            m = _PART_NUM_RE.search(name)
            if m:
                highest = max(highest, int(m.group(1)))
    except Exception:
        # لو فشل قراءة الـ state لأي سبب، نكمل بالرقم المحسوب من القرص
        # بس - أحسن من ما نوقف التسجيل بالكامل بسبب الحماية الإضافية دي.
        pass

    return highest + 1


STATUS_LABELS = {
    "recorded": "متسجل بس",
    "transcribed": "متفرّغ",
    "explained": "متفرّغ ومتشرّح",
}
STATUS_COLORS = {
    "recorded": "#8a8f98",
    "transcribed": "#b8860b",
    "explained": "#1f8a4c",
}

# لوحة الألوان الموحّدة لكل التصميم - عشان الشكل يبقى متناسق بدل ما كل
# زرار يكون بستايل مستقل عن التاني.
PALETTE = {
    "bg": "#f4f5f9",
    "card": "#ffffff",
    "border": "#e2e4ec",
    "text": "#22242c",
    "text_muted": "#6b6f7d",
    "accent": "#4c4ddc",
    "accent_dark": "#3d3eb0",
    "danger": "#c62828",
    "danger_dark": "#a92121",
    # لون أغمق وأشبع من "danger" العادي - مخصص بس لزرار "مسح المحاضرة
    # بالكامل" (أخطر إجراء في البرنامج، مالوش رجعة ومش زي باقي المسح
    # الانتقائي)، عشان يبان مختلف بصريًا عن زرار "امسح المحدد" العادي
    # رغم إن الاتنين "أحمر" في العموم.
    "danger_critical": "#7a1020",
    "danger_critical_dark": "#5c0c18",
    "success": "#1f8a4c",
    "success_dark": "#186e3c",
    "info": "#0f6fb0",
    "info_dark": "#0c5a8f",
    "warning": "#c9950c",
    "warning_bg": "#fff3e0",
    "neutral_bg": "#666666",
    # درجات أهدأ (Tier 2/3) - مستخدمة عشان تدرّج الأهمية البصرية بين
    # الزرار الرئيسي (الأقوى/الأشبع) والزراير الأقل أهمية تحته، بدل ما
    # كل الزراير تبان بنفس قوة اللون فتلخبط العين إيه الأهم فعلاً.
    "success_soft": "#4faa78",
    "success_soft_dark": "#3d8c62",
    "info_soft": "#4a90c4",
    "info_soft_dark": "#3a76a3",
    "accent_soft": "#7677e0",
    "accent_soft_dark": "#5f60c4",
    # لون زرار/نافذة التقييم (Feedback) - لون مميز (برتقالي) مختلف عن باقي
    # الأزرار عشان يبان إنه شيء منفصل عن أدوات المعالجة.
    "feedback": "#d97706",
    "feedback_dark": "#b45309",
}

# ألوان صناديق التمييز (blockquotes) في عارض النوتس - كل نوع من الصناديق
# اللي البرومبت بتاع Gemini بيولّدها (راجع EXPLAIN_PROMPT في process_lecture.py)
# ليه لون مختلف عشان يبقى واضح بصرياً من أول نظرة وقت المراجعة.
HIGHLIGHT_STYLES = {
    "💡": ("hl-important", "#fff8e1", "#d4a017"),   # مهم/تأكيد
    "🎯": ("hl-interview", "#eaf1ff", "#2f6fdb"),   # سؤال إنترفيو محتمل
    "⚠️": ("hl-warning", "#fdeaea", "#c0392b"),     # تنبيه/تحذير
    "✅": ("hl-task", "#e8f8ee", "#1f8a4c"),         # تاسك/مطلوب تنفيذه
    "📚": ("hl-resource", "#f1eafc", "#7b4fd1"),     # مصدر إضافي
    "📌": ("hl-definition", "#eaf6f8", "#1690a0"),   # تعريف
    "🔁": ("hl-summary", "#f2f2f2", "#6b6f7d"),      # خلاصة
    "🧩": ("hl-example", "#fff1e6", "#d4772c"),      # مثال محلول
    "🕒": ("hl-deadline", "#fdecec", "#b03a2e"),     # ميعاد/امتحان
    "🔧": ("hl-correction", "#fdf1e3", "#e67e22"),   # تصحيح (اختياري)
    "💬": ("hl-addition", "#e8f8f5", "#16a085"),     # إضافة من المدوّن (اختياري)
    "🎓": ("hl-exam", "#f3ecfb", "#9b59b6"),         # سؤال امتحان محتمل
    "🚩": ("hl-redflag", "#fde8e8", "#d93025"),      # تحذير سريري (طب)
    "⚖️": ("hl-case-law", "#eef0fb", "#5b5fc7"),      # تطبيق على واقعة (قانون)
    "🗣️": ("hl-usage", "#e6f7f5", "#0e9488"),         # مثال استخدام (لغات)
    "📖": ("hl-historical", "#fbf0e4", "#b8860b"),    # حالة توضيحية (تاريخ/علوم إنسانية)
    "📅": ("hl-next-meeting", "#eaf3fc", "#1a73e8"),  # ميعاد الاجتماع القادم
}


def _faded_white(bg_hex: str, alpha: float = 0.8) -> str:
    """بترجع لون solid (6 خانات hex، بدون قناة alpha) بيحاكي شكل أبيض
    شفاف بنسبة alpha فوق bg_hex - عشان Tk العادي (على عكس CSS) مش بيدعم
    صيغة الـ 8 خانات ("#rrggbbaa") خالص وبيرمي "invalid color name" لو
    استخدمناها كـ fg/bg مباشرة. هنا بنعمل المزج يدويًا وقت التشغيل بدل
    ما نثبّت لون مخلوط مسبقًا - عشان يفضل صحيح تلقائيًا مهما اتغيّر لون
    الخلفية (bg_hex) اللي بتتحط فوقه."""
    bg_hex = bg_hex.lstrip("#")
    r, g, b = int(bg_hex[0:2], 16), int(bg_hex[2:4], 16), int(bg_hex[4:6], 16)
    blend = lambda c: round(c + (255 - c) * alpha)
    return f"#{blend(r):02x}{blend(g):02x}{blend(b):02x}"


def _colorize_blockquotes(html_body: str) -> str:
    """
    بتدوّر على كل <blockquote> في HTML الناتج من الماركداون، وتشوف بيبدأ
    بأنهي إيموجي من HIGHLIGHT_STYLES، وتضيفله class مناسب عشان الـ CSS
    يلوّنه بلونه الخاص بدل ما كل الصناديق تبقى بنفس اللون الأصفر الموحّد.
    """
    def repl(match: "re.Match") -> str:
        inner = match.group(1)
        stripped = re.sub(r"^\s*<p>", "", inner).lstrip()
        for emoji, (css_class, _bg, _border) in HIGHLIGHT_STYLES.items():
            if stripped.startswith(emoji):
                return f'<blockquote class="{css_class}">{inner}</blockquote>'
        return match.group(0)

    return re.sub(r"<blockquote>(.*?)</blockquote>", repl, html_body, flags=re.DOTALL)


class _Tooltip:
    """Tooltip بسيط بيظهر لما الماوس يوقف على أي widget."""

    def __init__(self, widget, text: str, delay_ms: int = 500):
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self._after_id = None
        self._tip_win = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        self._after_id = self.widget.after(self.delay_ms, self._show)

    def _cancel(self):
        if self._after_id is not None:
            self.widget.after_cancel(self._after_id)
            self._after_id = None

    def _show(self):
        if self._tip_win is not None:
            return
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self._tip_win = tk.Toplevel(self.widget)
        self._tip_win.wm_overrideredirect(True)
        self._tip_win.wm_geometry(f"+{x}+{y}")
        label = tk.Label(
            self._tip_win, text=self.text, justify="right",
            background="#2b2d38", foreground="#ffffff",
            relief="solid", borderwidth=0,
            font=("Segoe UI", 9), padx=8, pady=4,
        )
        label.pack()

    def _hide(self, _event=None):
        self._cancel()
        if self._tip_win is not None:
            self._tip_win.destroy()
            self._tip_win = None


def _add_tooltip(widget, text: str):
    _Tooltip(widget, text)


def _beep():
    """تنبيه صوتي بسيط، وميهمش لو فشل (مثلاً على نظام مش بيدعمه)."""
    try:
        import winsound
        winsound.MessageBeep()
    except Exception:
        try:
            print("\a", end="", flush=True)
        except Exception:
            pass


def show_info(title, message):
    return messagebox.showinfo(title, message)


def show_warning(title, message):
    return messagebox.showwarning(title, message)


def show_error(title, message):
    return messagebox.showerror(title, message)


def ask_yesno(title, message):
    return messagebox.askyesno(title, message)


def _fmt_min_mb(minutes: float, mb: float) -> str:
    """نص المدة/الحجم بالإنجليزي بالكامل ("6.2 min | 0.1 MB") بدل خلط
    كلمة عربي ("دقيقة") مع أرقام و"MB" في نفس اللابل - الخلط ده هو اللي
    كان بيخلي Tk يلخبط ترتيب العرض جوه سياق RTL. نص إنجليزي بالكامل زي
    ده بيتعرض بترتيبه الصح دايمًا بغض النظر عن اتجاه اللي حواليه."""
    return f"{minutes:.1f} min | {mb:.1f} MB"


# =========================================================================
# عزل الاتجاه (Unicode Bidi Isolates) لسجل الأحداث
# -------------------------------------------------------------------------
# سطر اللوج بيخلط عربي + إنجليزي (أسماء أجهزة) + أرقام/وقت + أقواس متداخلة
# + أسهم/إيموجي. تشغيل السطر كله دفعة واحدة على get_display() (اللي بتنفذ
# UAX#9) بيتلخبط في الحالتين دول بالذات: (1) أقواس متداخلة زي
# "(Realtek(R) Audio)" واللي بتاعتها mirroring حسب الـ embedding level،
# و(2) رموز محايدة زي → و⚠️ بتاخد اتجاه غير متوقع من الحرف اللي جنبها.
#
# الحل: بدل ما نسيب get_display() تحاول "تخمّن" ترتيب السطر المعقد كله،
# بنحوّط كل جزء لاتيني/رقمي/رمزي بعلامات عزل LRI...PDI عشان يتعامل معاه
# كجزيرة متماسكة منفصلة عن سياق العربي المحيط بيه - وده حل عام بيغطي أي
# رسالة جديدة تتضاف بعدين، مش باتش لكل رسالة لوحدها.
# =========================================================================
LRI = "\u2066"  # Left-to-Right Isolate
PDI = "\u2069"  # Pop Directional Isolate

_NON_ARABIC_RUN_RE = re.compile(
    r"[A-Za-z0-9\(\)\[\]\-_./:%→←↔⚠✓✗🎧🔊🔴⏱⏳✅💡🗑↩📌📋]+"
    r"(?:[ \t]+[A-Za-z0-9\(\)\[\]\-_./:%→←↔]+)*"
)


def _isolate_ltr_runs(text: str) -> str:
    """يحوّط أي جزء لاتيني/رقمي/رمزي داخل السطر بعلامات LRI...PDI عشان
    خوارزمية bidi تعامله كوحدة منفصلة، بدل ما تدمجه جوه سياق العربي وتكسر
    ترتيب الأقواس/الأسهم اللي جواه.
    مخصصة لسجل الأحداث (Text widget) بس، اللي بيعدي على python-bidi
    بشكل منفصل (_bidi_display) وبيفهم LRI/PDI صح لأنه بيعمل المعالجة
    بالكود مش بالاعتماد على محرك رسم ويندوز. لعناصر Tk العادية (Label/
    زرار/عنوان نافذة) استخدم _isolate_ltr_runs_label بدلها - راجع
    الكومنت على LRE/PDF تحت ليه الاتنين مش نفس الحاجة."""
    return _NON_ARABIC_RUN_RE.sub(lambda m: f"{LRI}{m.group(0)}{PDI}", text)


# LRE/PDF (Left-to-Right Embedding / Pop Directional Formatting) - من
# يونيكود 3.0 (قديمة جدًا)، على عكس LRI/PDI فوق (يونيكود 6.3، 2013).
# عناصر Tk العادية (Label, Button, عنوان نافذة...) على ويندوز بتتعرض عن
# طريق Uniscribe - محرك قديم (مُستبدل بـ DirectWrite من مايكروسوفت نفسها
# من زمان) واتوقف تطويره قبل ما الـ isolates تتضاف لليونيكود، فمش عارف
# يتعامل معاها كعلامة اتجاه خفية - بيعرضها كمربعات فاضية (tofu) زي أي
# رمز مش معروف ليه. LRE/PDF قديمة بما يكفي إن Uniscribe يفهمها ويتعامل
# معاها صح كعلامة اتجاه (بدون ما تظهر كحرف خالص).
LRE = "\u202A"
PDF = "\u202C"


def _isolate_ltr_runs_label(text: str) -> str:
    """زي _isolate_ltr_runs بالظبط (نفس الـ regex)، بس بعلامات LRE...PDF
    بدل LRI...PDI - مخصصة لأي نص بيتحط في Label/Button/عنوان نافذة Tk
    عادي (مش جوه سجل الأحداث)."""
    return _NON_ARABIC_RUN_RE.sub(lambda m: f"{LRE}{m.group(0)}{PDF}", text)


_HEADPHONE_NAME_KEYWORDS = (
    "headphone", "headset", "earphone", "earbud", "airpods",
    "buds", "wh-", "سماعة", "سماعات",
)


def _device_type_emoji(device_name: str) -> str:
    """ايموجي تقريبي حسب نوع جهاز الإخراج الحالي، بناءً على اسمه: 🎧
    للسماعات (headphone/headset/earbuds...)، 🔊 لأي حاجة تانية (سبيكرز
    الجهاز، شاشة خارجية، إلخ). مفيش API في soundcard بيوضح نوع الجهاز
    الفعلي، فده أفضل تقريب متاح من الاسم بس."""
    name = (device_name or "").lower()
    if any(kw in name for kw in _HEADPHONE_NAME_KEYWORDS):
        return "🎧"
    return "🔊"


def _get_default_app_name(ext: str = ".md") -> str:
    """
    بيجيب اسم البرنامج الافتراضي المربوط بامتداد الملف ده على ويندوز
    (فعلياً، مش افتراض)، عشان زرار "افتح الملف" يوضح صح هيفتح بإيه.
    بيرجع اسم عام ("البرنامج الافتراضي") لو التعرف فشل أو مش على ويندوز.
    """
    try:
        import ctypes

        ASSOCF_NONE = 0
        ASSOCSTR_FRIENDLYAPPNAME = 6

        shlwapi = ctypes.windll.shlwapi
        buf_len = ctypes.c_uint(0)
        shlwapi.AssocQueryStringW(
            ASSOCF_NONE, ASSOCSTR_FRIENDLYAPPNAME, ext, None, None, ctypes.byref(buf_len)
        )
        if buf_len.value == 0:
            return "البرنامج الافتراضي"

        buf = ctypes.create_unicode_buffer(buf_len.value)
        result = shlwapi.AssocQueryStringW(
            ASSOCF_NONE, ASSOCSTR_FRIENDLYAPPNAME, ext, None, buf, ctypes.byref(buf_len)
        )
        if result != 0 or not buf.value:
            return "البرنامج الافتراضي"
        return buf.value
    except Exception:
        return "البرنامج الافتراضي"


class StudyApp:
    APP_NAME = "StudyNotes"

    def __init__(self, root: tk.Tk):
        self.root = root
        self._update_title()
        self.root.geometry("980x800")
        self.root.minsize(860, 660)
        # لو الشاشة نفسها أقصر من الحجم المطلوب، نقلّل ارتفاع النافذة
        # عشان "سجل الأحداث" ميتقفلش برّه حدود الشاشة تحت التاسك بار.
        screen_h = self.root.winfo_screenheight()
        if screen_h - 90 < 800:
            self.root.geometry(f"980x{max(660, screen_h - 90)}")
        self.root.configure(bg=PALETTE["bg"])

        self.audio_queue: "queue.Queue[np.ndarray]" = queue.Queue(maxsize=120)
        self.stop_flag = threading.Event()
        self.recording = False
        self.current_lecture = None
        self._lecture_filter = "all"  # "all" / "lecture" / "meeting" - فلتر القايمة المنسدلة
        self._capture_thread = None
        self._write_thread = None
        self.chunk_vars = {}

        self._recording_start_time = None
        self._active_recording_path = None  # مسار الملف اللي بيتكتب فيه دلوقتي فعليًا (مستبعد من قايمة الأجزاء لحد ما يتقفل)
        self._pause_started_at = None  # وقت بدء الاستراحة الحالية، لو فيه
        self._elapsed_timer_job = None
        self._last_long_reminder_minutes = 0
        self._log_plain_lines: list[str] = []

        self.paused = False
        self._processing = False  # في تفريغ/تلخيص شغال دلوقتي (لتحذير الإغلاق)
        self._processing_thread = None  # تتبع الثريد النشط لمنع بدء عملية تانية قبل استقرار الإلغاء
        self._cancel_processing_event = threading.Event()
        self._user_registration_started = False
        process_lecture.set_cancel_event(self._cancel_processing_event)

        self._setup_style()
        self._build_ui()
        self._refresh_lecture_list()
        self._bind_shortcuts()

        process_lecture.set_logger(self._log_threadsafe)
        process_lecture.set_progress_callback(self._progress_threadsafe)

        self._refresh_api_status_label()
        # نأجل الفحوصات دي شوية عشان الواجهة الرئيسية تكمل تظهر وترسم الأول
        # (خصوصًا نافذة إعداد أول تشغيل - المفروض تظهر فوق واجهة ظاهرة
        # بالفعل، مش قبلها).
        self.root.after(150, self._startup_checks)
        # نبعت أي تقييمات اتحفظت محليًا قبل كده (لو السيرفر كان مش متاح) -
        # في الخلفية ومن غير ما يظهر أي حاجة للمستخدم.
        self.root.after(4000, evaluation.flush_pending_async)
        # فحص هادي عن تحديث جديد في الخلفية - لو مفيش تحديث، مفيش أي حاجة
        # هتظهر لليوزر خالص. لو فيه، هيظهرله بوكس بسيط يسأله يوافق ولا لأ.
        self.root.after(2500, lambda: self._check_for_update(manual=False))
        # تحديث سلسلة الموديلات (model_config.json) مرة عند فتح البرنامج -
        # في ثريد منفصل عشان ميأخرش فتح الواجهة. تحديث إضافي بيحصل كمان
        # عند كل دوس على زراير "فرّغ/لخّص" (_refresh_remote_config_async
        # تحت) - موجودة هنا كمان عشان أول محاضرة في الجلسة تاخد نسخة
        # محدّثة حتى لو المستخدم ضغط بسرعة قبل ما الفحص هنا يخلص.
        self._refresh_remote_config_async()

    def _refresh_remote_config_async(self):
        """فحص model_config.json في ثريد منفصل (مش بيوقف أو يأخّر أي
        زرار) - remote_config.refresh() بترجع بهدوء لو مفيش نت، فمفيش
        داعي try/except هنا."""
        threading.Thread(target=process_lecture.remote_config.refresh, daemon=True).start()

    # ---------------------------------------------------------- Startup checks
    def _startup_checks(self):
        """فحوصات أول تشغيل: مفاتيح API، هوية المستخدم، ffmpeg، جهاز صوت افتراضي -
        كل واحدة بتوريك تنبيه واضح أول ما البرنامج يفتح بدل ما تكتشفها بعد
        فشل عملية كاملة."""
        import first_run_setup
        if not first_run_setup.keys_configured():
            first_run_setup.show_dialog(self.root, PALETTE, on_done=self._on_first_run_setup_done)
            return  # النافذة دي إجبارية - باقي الفحوصات هتتنفذ بعدها لو كمّل

        if not first_run_setup.identity_configured():
            first_run_setup.prompt_for_user_identity(
                self.root, PALETTE, on_done=self._on_identity_configured
            )
            return  # نافذة الاسم إجبارية للمستخدمين الجدد على التحديث ده - الفحوصات تكمل بعدها

        self._trigger_user_registration(first_run_setup)

        if not ffmpeg_available():
            show_warning(
                "ffmpeg مش متثبت",
                "ffmpeg مش موجود على جهازك. البرنامج هيشتغل عادي، بس ملفات "
                "الصوت هتفضل FLAC (حجم أكبر بكتير) بدل ما تتضغط تلقائي لـ Opus.\n\n"
                "لتثبيته على ويندوز: افتح Terminal واكتب winget install ffmpeg",
            )

        try:
            sc.default_speaker()
        except Exception:
            show_warning(
                "مفيش جهاز صوت افتراضي",
                "مقدرش ألاقي جهاز إخراج صوت افتراضي على الجهاز ده. التسجيل "
                "مش هيشتغل صح لحد ما يبقى فيه جهاز صوت متوصل ومفعّل.",
            )

    # ---------------------------------------------------------- Auto-update
    def _check_for_update(self, manual: bool):
        """
        بيشيك في ثريد منفصل (عشان الواجهة متجمّدش وقت الاتصال بالنت)،
        وبيرجع النتيجة للواجهة الرئيسية بأمان عن طريق self.root.after.

        manual=True (اليوزر دوس زرار Check Update بنفسه): لو مفيش تحديث،
        بنقوله صراحة "إنت شغال بآخر نسخة".
        manual=False (فحص تلقائي وقت الفتح): لو مفيش تحديث، مفيش أي حاجة
        هتظهر خالص - عشان مانزعجش اليوزر كل مرة يفتح البرنامج فيها.
        """
        if manual:
            self._log("🔄 بيشيك على وجود تحديث جديد...")

        def worker():
            info = updater.check_for_update(APP_VERSION)
            self.root.after(0, lambda: self._on_update_check_done(info, manual))

        threading.Thread(target=worker, daemon=True).start()

    def _mark_update_available(self, available: bool):
        """لو فيه نسخة أحدث: الاسم يتغير لـ "تحديث جديد متاح" (نفس اللون)."""
        btn = getattr(self, "update_btn", None)
        if btn is None:
            return
        btn.config(text="🔔 تحديث جديد متاح" if available else "🔄 التحقق من التحديث")

    def _on_update_check_done(self, info: dict | None, manual: bool):
        self._mark_update_available(info is not None)
        if info is None:
            if manual:
                self._log(f"✓ إنت شغال بآخر نسخة (v{APP_VERSION}).")
                show_info("Check Update", f"You're up to date.\nStudyNotes v{APP_VERSION} is the latest version.")
            return

        new_version = info["version"]
        self._log(f"🎉 فيه نسخة جديدة متاحة: v{new_version} (إنت شغال بـ v{APP_VERSION})")

        notes = info.get("notes") or ""
        notes_preview = f"\n\nWhat's new:\n{notes[:300]}" if notes else ""
        agreed = ask_yesno(
            "Update Available",
            f"A new version of StudyNotes is available: v{new_version}\n"
            f"You're currently on v{APP_VERSION}."
            f"{notes_preview}\n\nWould you like to update now? "
            "(It will download and install automatically - no action needed from you.)",
        )
        if agreed:
            self._download_and_install_update(
                info["download_url"], new_version, expected_sha256=info.get("sha256")
            )

    def _download_and_install_update(
        self, download_url: str, new_version: str, expected_sha256: str | None = None
    ):
        """
        بتنزّل ملف التثبيت في الخلفية مع عرض تقدّم بسيط، وبعد ما يخلص
        التنزيل والتحقق من سلامة الملف، بتقفل البرنامج الحالي وتشغّل التثبيت.
        """
        progress_win = tk.Toplevel(self.root)
        progress_win.title("Downloading Update...")
        progress_win.geometry("380x120")
        progress_win.configure(bg=PALETTE["bg"])
        progress_win.transient(self.root)
        progress_win.resizable(False, False)
        progress_win.protocol("WM_DELETE_WINDOW", lambda: None)  # منع قفلها يدوي أثناء التحميل

        label = tk.Label(
            progress_win, text=f"Downloading version {new_version}...",
            bg=PALETTE["bg"], fg=PALETTE["text"], font=("Segoe UI", 10),
        )
        label.pack(pady=(18, 8))
        bar = ttk.Progressbar(progress_win, length=320, mode="determinate", maximum=100)
        bar.pack(pady=4)

        def on_progress(pct: int):
            self.root.after(0, lambda: bar.config(value=pct))

        def worker():
            try:
                installer_path = updater.download_installer(
                    download_url,
                    on_progress=on_progress,
                    version=new_version,
                    expected_sha256=expected_sha256,
                )
            except Exception as e:
                self.root.after(0, lambda: self._on_update_download_failed(progress_win, e))
                return
            self.root.after(0, lambda: self._on_update_downloaded(progress_win, installer_path))

        threading.Thread(target=worker, daemon=True).start()

    def _on_update_download_failed(self, progress_win: tk.Toplevel, error: Exception):
        progress_win.destroy()
        self._log(f"⚠ فشل تحميل التحديث: {error}")
        show_error(
            "Download Failed",
            f"Couldn't download the update. Please check your internet connection and try again.\n\nDetails: {error}",
        )

    def _on_update_downloaded(self, progress_win: tk.Toplevel, installer_path):
        progress_win.destroy()
        self._log("✓ اتحمّل التحديث - هيفتح برنامج التثبيت دلوقتي.")
        # بنوضّح لليوزر إن نافذة تثبيت هتفتح وهو المفروض يكمّلها بنفسه
        # (Next / Install) قبل ما نقفل البرنامج الحالي - عشان ميستغربش
        # لما يشوف نافذة جديدة فجأة.
        show_info(
            "Installer Ready",
            "The installer window will open now. Please complete the setup "
            "(Next \u2192 Install) to finish updating StudyNotes.\n\n"
            "This app will close once the installer opens.",
        )
        try:
            updater.launch_installer(installer_path)
        except Exception as e:
            show_error("Installation Failed", f"Couldn't launch the installer.\n\nDetails: {e}")
            return
        # نقفل البرنامج الحالي عشان ملفاته تبقى حرة للتثبيت يكتب عليها -
        # لو كان لسه شغال، CloseApplications في ملف الـ .iss كمان بيتكفّل
        # بقفله تلقائي من جوه المثبّت نفسه كخط دفاع إضافي.
        self.root.destroy()

    def _on_first_run_setup_done(
        self, gemini_saved, groq_saved, gemini_rejected, groq_rejected,
        nvidia_saved=False, nvidia_rejected=False,
    ):
        self._refresh_api_status_label()
        saved = [n for n, ok in (
            ("Gemini", gemini_saved), ("Groq", groq_saved), ("NVIDIA", nvidia_saved),
        ) if ok]
        if saved:
            self._log(f"✓ تم حفظ مفتاح/مفاتيح API بنجاح: {'، '.join(saved)}")
        if gemini_rejected:
            self._log("⚠ مفتاح Gemini اللي دخلته مش صالح - اتجاهل. تقدر تضيفه لاحقًا في ملف .env يدويًا.")
        if groq_rejected:
            self._log("⚠ مفتاح Groq اللي دخلته مش صالح - اتجاهل. تقدر تضيفه لاحقًا في ملف .env يدويًا.")
        if nvidia_rejected:
            self._log("⚠ مفتاح NVIDIA اللي دخلته مش صالح - اتجاهل. تقدر تضيفه لاحقًا في ملف .env يدويًا.")
        # نكمّل باقي فحوصات أول تشغيل (ffmpeg / جهاز الصوت / تسجيل المستخدم)
        # بعد ما نافذة المفاتيح تقفل
        self.root.after(100, self._startup_checks)

    def _on_identity_configured(self, user_name: str, user_id: str):
        self._log(f"👋 أهلاً يا {user_name}!")
        self.root.after(100, self._startup_checks)

    def _trigger_user_registration(self, first_run_setup_mod=None):
        """يرسل/يحدّث هوية المستخدم لجدول users في Supabase بصمت في الخلفية
        مرة واحدة عند بدء الجلسة."""
        if self._user_registration_started:
            return
        if first_run_setup_mod is None:
            import first_run_setup as first_run_setup_mod
        user_id = first_run_setup_mod.get_user_id()
        user_name = first_run_setup_mod.get_user_name()
        if user_id and user_name:
            self._user_registration_started = True
            evaluation.register_user_async(user_id, user_name, APP_VERSION)

    def _refresh_api_status_label(self):
        gemini_ok = bool(process_lecture.GEMINI_API_KEY.strip())
        groq_ok = bool(process_lecture.GROQ_API_KEY.strip())
        nvidia_ok = bool(process_lecture.NVIDIA_API_KEY.strip())
        gemini_text = f"Gemini {'✓' if gemini_ok else '✗'}"
        groq_text = f"Groq {'✓' if groq_ok else '✗'}"
        nvidia_text = f"NVIDIA {'✓' if nvidia_ok else '➕'}"
        parts = [gemini_text, groq_text, nvidia_text]
        color = PALETTE["success"] if (gemini_ok and groq_ok) else PALETTE["danger"]
        self.api_status_label.config(text=f"🔑 {'  |  '.join(parts)}", foreground=color)

    # ---------------------------------------------------------- Style
    def _setup_style(self):
        """ثيم ttk موحّد لكل الفريمات/الكومبوبوكس/الـ checkbuttons، عشان
        الشكل يبقى متناسق بدل خليط ثيمات وألوان افتراضية مختلفة."""
        style = ttk.Style()
        try:
            style.theme_use("vista")
        except Exception:
            try:
                style.theme_use("clam")
            except Exception:
                pass

        style.configure("TFrame", background=PALETTE["bg"])
        style.configure(
            "Card.TLabelframe", background=PALETTE["card"],
        )
        style.configure(
            "Card.TLabelframe.Label", background=PALETTE["card"],
            foreground=PALETTE["text"], font=("Segoe UI", 10, "bold"),
        )
        style.configure("Card.TFrame", background=PALETTE["card"])
        style.configure(
            "Muted.TLabel", background=PALETTE["card"],
            foreground=PALETTE["text_muted"], font=("Segoe UI", 9),
        )
        style.configure(
            "Header.TLabel", background=PALETTE["bg"],
            foreground=PALETTE["text"], font=("Segoe UI", 15, "bold"),
        )
        style.configure(
            "Badge.TLabel", background=PALETTE["bg"],
            foreground=PALETTE["warning"], font=("Segoe UI", 9, "bold"),
        )
        style.configure(
            "Total.TLabel", background=PALETTE["card"],
            foreground=PALETTE["accent_dark"], font=("Segoe UI", 9, "bold"),
        )
        style.configure(
            "Toolbar.TButton", font=("Segoe UI", 9), padding=(10, 5),
        )
        # شريط تقدّم بحجم/لون واضح ومحدود العرض، بدل الستايل الافتراضي
        # المسطح اللي كان بيبان كخط رفيع ممتد على عرض الكارت كله.
        style.configure(
            "App.Horizontal.TProgressbar",
            troughcolor=PALETTE["border"], background=PALETTE["accent"],
            bordercolor=PALETTE["border"], lightcolor=PALETTE["accent"],
            darkcolor=PALETTE["accent"], thickness=10,
        )

    def _card_button(self, parent, text, command, bg, bg_hover, fg="white",
                      font=("Segoe UI", 10, "bold"), **kw):
        """زرار مصبوغ موحّد الشكل (padding/relief/hover) - عشان كل زراير
        الألوان في البرنامج تبقى بنفس الطراز بدل ستايلات متفرقة."""
        btn = tk.Button(
            parent, text=text, command=command,
            font=font, bg=bg, fg=fg,
            activebackground=bg_hover, activeforeground=fg,
            cursor="hand2",
            highlightthickness=0,
            relief=kw.pop("relief", "flat"),
            bd=kw.pop("bd", 0),
            padx=kw.pop("padx", 14), pady=kw.pop("pady", 8),
            **kw,
        )
        btn._normal_bg = bg
        btn.bind("<Enter>", lambda e: btn.config(bg=bg_hover))
        btn.bind("<Leave>", lambda e: btn.config(bg=btn._normal_bg))
        return btn

    def _outline_button(self, parent, text, command, color, **kw):
        btn = tk.Button(
            parent, text=text, command=command,
            font=("Segoe UI", 9, "bold"), bg="#ffffff", fg=color,
            activebackground="#f0f1ff", activeforeground=color,
            relief="solid", bd=1, highlightbackground=color,
            cursor="hand2", padx=kw.pop("padx", 12), pady=kw.pop("pady", 6),
            **kw,
        )
        btn.bind("<Enter>", lambda e: btn.config(bg="#f0f1ff"))
        btn.bind("<Leave>", lambda e: btn.config(bg="#ffffff"))
        return btn

    # ---------------------------------------------------------- Shortcuts
    def _bind_shortcuts(self):
        """
        Space / Ctrl+R لبدء أو إيقاف التسجيل من غير الماوس. مربوطة على
        مستوى الـ root، لكن بنتجاهلها لو الفوكس في حقل كتابة (زي اسم
        محاضرة جديدة) عشان مايبقاش الضغط على مسافة أثناء الكتابة يوقف
        التسجيل بالغلط.
        """

        def handle_space(event):
            widget = event.widget
            if isinstance(widget, (tk.Entry, tk.Text)):
                return  # سيبها تكتب مسافة عادي
            self._toggle_recording()
            return "break"

        self.root.bind("<space>", handle_space)
        self.root.bind("<Control-r>", lambda e: self._toggle_recording())
        self.root.bind("<Control-R>", lambda e: self._toggle_recording())

    # ---------------------------------------------------------- UI Layout
    def _build_ui(self):
        pad = {"padx": 12, "pady": 5}

        # ---------- المحاضرة/الجلسة ----------
        # (شلنا صف هيدر منفصل بعنوان البرنامج عشان نوفّر مساحة رأسية -
        # اسم البرنامج أصلاً ظاهر في شريط عنوان النافذة فوق)
        frame_top = ttk.LabelFrame(self.root, text="🎓 المحاضرة / الجلسة", style="Card.TLabelframe")
        frame_top.pack(fill="x", padx=12, pady=(10, 5))

        # الصف ده كان فيه 5 عناصر مكدّسة جنب بعض في سطر واحد (قايمة
        # المحاضرات + زرار جديدة + badge الـ pending + حالة المفاتيح +
        # زرار الموديلات)، ومجموع عرضهم الطبيعي بيعدّي 1100px بسهولة -
        # أكبر من عرض الشاشة الافتراضي نفسه. النتيجة: العناصر كانت بتتقص
        # أو تختفي حتى في الحجم الافتراضي، مش بس لما الشاشة تتصغّر. الحل:
        # نقسّم لصفين - صف علوي لعناصر الجلسة (قايمة المحاضرات + جديدة)،
        # وصف تاني لحالة المفاتيح وزرار الموديلات - كل صف بمفرده بقى
        # محتاج مساحة أقل بكتير وثابت حتى مع تصغير الشاشة.
        # فلتر سريع (شرائح مجزّأة) في صف مستقل فوق صف الكومبوبوكس - مفيد
        # بس لما يبقى فيه عدد كبير من الجلسات المتراكمة ومختلطة (محاضرات
        # + اجتماعات)، فالقايمة المنسدلة تبقى طويلة والوصول لنوع معين
        # فيها بياخد وقت. الفلتر بيأثر بس على القايمة المعروضة في
        # الكومبوبوكس - مش بيمسح ولا بيلمس أي بيانات، والمحاضرة المفتوحة
        # حاليًا (current_lecture) بتفضل زي ما هي حتى لو مش مطابقة للفلتر
        # الحالي. الصف ده بيحتوي على الشرائح بس - زرار "جديدة" والقلم
        # والكومبوبوكس وباقي البادچات كلهم في top_row1 تحته زي ما كانوا
        # من الأول، متأثروش خالص.
        top_row_filters = ttk.Frame(frame_top, style="Card.TFrame")
        top_row_filters.pack(fill="x", padx=10, pady=(10, 0))

        self._filter_chips: dict[str, tk.Label] = {}
        for key in ("all", "lecture", "meeting"):
            chip = tk.Label(
                top_row_filters, font=("Segoe UI", 8, "bold"), cursor="hand2",
                padx=10, pady=3, relief="solid", bd=1,
            )
            chip.pack(side="right", padx=(4, 0))
            chip.bind("<Button-1>", lambda e, k=key: self._set_lecture_filter(k))
            self._filter_chips[key] = chip
        _add_tooltip(self._filter_chips["all"], "اعرض كل الجلسات")
        _add_tooltip(self._filter_chips["lecture"], "اعرض المحاضرات بس")
        _add_tooltip(self._filter_chips["meeting"], "اعرض الاجتماعات بس")

        top_row1 = ttk.Frame(frame_top, style="Card.TFrame")
        top_row1.pack(fill="x", padx=10, pady=(6, 4))

        top_row2 = ttk.Frame(frame_top, style="Card.TFrame")
        top_row2.pack(fill="x", padx=10, pady=(0, 10))

        self.lecture_var = tk.StringVar()
        self.lecture_combo = ttk.Combobox(
            top_row1, textvariable=self.lecture_var, state="readonly", width=42,
            justify="right",
        )
        self.lecture_combo.pack(side="right")
        self.lecture_combo.bind("<<ComboboxSelected>>", lambda e: self._on_lecture_change())

        # أيقونة قلم لزيقة (مش زرار نصي منفصل) ملاصقة للكومبوبوكس مباشرة
        # - دوسة واحدة تفتح نافذة تغيير اسم المحاضرة المحددة حاليًا.
        # صورة PNG حقيقية (assets/logos/edit_pencil.png) بدل إيموجي ✏️ -
        # الإيموجي ده بالذات بيترندر كرمز غلط (مربع/ظرف) على شوية خطوط
        # ويندوز، فمش مضمون شكله زي ما متوقع (نفس سبب استخدام _load_logo
        # للوجوهات المزوّدين بدل إيموجي علم/رمز لكل واحد منهم).
        import first_run_setup
        _rename_icon = first_run_setup._load_logo("edit_pencil.png", size=16)
        self.rename_lecture_btn = tk.Label(
            top_row1, image=_rename_icon, text="" if _rename_icon else "✎",
            font=("Segoe UI", 11), bg=PALETTE["card"], fg=PALETTE["text"],
            cursor="hand2",
        )
        self.rename_lecture_btn.image = _rename_icon  # مرجع يمنع الـ garbage collection
        self.rename_lecture_btn.pack(side="right", padx=(0, 4))
        self.rename_lecture_btn.bind("<Button-1>", lambda e: self._rename_lecture_dialog())
        _add_tooltip(self.rename_lecture_btn, "غيّر اسم المحاضرة المحددة")

        new_lecture_btn = self._outline_button(
            top_row1, "➕ جديدة", self._new_lecture_dialog, PALETTE["accent"],
        )
        new_lecture_btn.pack(side="right", padx=10)
        _add_tooltip(new_lecture_btn, "إنشاء محاضرة/جلسة جديدة بالاسم")

        self.pending_badge = ttk.Label(top_row1, text="", style="Badge.TLabel", background=PALETTE["card"])
        self.pending_badge.pack(side="left", padx=2)

        self.session_type_badge = ttk.Label(
            top_row1, text="", background=PALETTE["card"], font=("Segoe UI", 9, "bold"),
        )
        self.session_type_badge.pack(side="left", padx=(6, 2))

        # حالة مفاتيح الـ API الحالية - عشان المستخدم يعرف من أول نظرة لو
        # في مزوّد ناقص، بدل ما يكتشف بس وقت فشل عملية تفريغ/تلخيص
        self.api_status_label = ttk.Label(
            top_row2, text="", background=PALETTE["card"], font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        )
        self.api_status_label.pack(side="left")
        self.api_status_label.bind("<Button-1>", lambda e: self._open_api_keys_manager())
        _add_tooltip(self.api_status_label, "Click to view, update, or add API keys")

        settings_btn = self._card_button(
            top_row2, "⚙ الموديلات", self._show_model_settings_dialog,
            PALETTE["accent_soft"], PALETTE["accent_soft_dark"],
            font=("Segoe UI", 9, "bold"), padx=10, pady=5,
        )
        settings_btn.pack(side="left", padx=(10, 0))
        _add_tooltip(settings_btn, "Manually choose the transcription model and the summarization/notes model.")

        feedback_btn = self._card_button(
            top_row2, "💬 قيّم البرنامج", self._show_feedback_dialog,
            PALETTE["feedback"], PALETTE["feedback_dark"],
            font=("Segoe UI", 9, "bold"), padx=10, pady=5,
        )
        feedback_btn.pack(side="left", padx=(8, 0))
        _add_tooltip(feedback_btn, "Rate the app and tell us what to improve or what problems you found.")

        self.update_btn = self._card_button(
            top_row2, "🔄 التحقق من التحديث", lambda: self._check_for_update(manual=True),
            PALETTE["info"], PALETTE["info_dark"],
            font=("Segoe UI", 9, "bold"), padx=10, pady=5,
        )
        self.update_btn.pack(side="left", padx=(8, 0))
        _add_tooltip(self.update_btn, "يشيك هل فيه نسخة أحدث من StudyNotes على GitHub.")

        ttk.Label(
            top_row2, text=f"v{APP_VERSION}", foreground=PALETTE["text_muted"],
            background=PALETTE["card"], font=("Segoe UI", 8),
        ).pack(side="left", padx=(6, 0))

        # ---------- التحكم في التسجيل ----------
        frame_controls = ttk.LabelFrame(self.root, text="⏺ التسجيل", style="Card.TLabelframe")
        frame_controls.pack(fill="x", **pad)
        controls_row = ttk.Frame(frame_controls, style="Card.TFrame")
        controls_row.pack(fill="x", padx=10, pady=6)

        self.record_btn = self._card_button(
            controls_row, "▶️  ابدأ التسجيل", self._toggle_recording,
            PALETTE["danger"], PALETTE["danger_dark"],
        )
        self.record_btn.pack(side="right")
        _add_tooltip(self.record_btn, "بدء/إيقاف التسجيل (اختصار: Ctrl+R أو Space)")

        self.pause_btn = self._outline_button(
            controls_row, "⏸ إيقاف مؤقت", self._toggle_pause, PALETTE["warning"],
        )
        # بيبان بس وقت التسجيل الفعلي - مفيش معنى لإيقاف مؤقت وإحنا واقفين أصلاً
        _add_tooltip(self.pause_btn, "وقف التقاط الصوت مؤقتاً (زي استراحة) من غير ما تقفل الجزء الحالي")

        self.status_label = ttk.Label(
            controls_row, text="✅ جاهز", foreground=PALETTE["text_muted"],
            background=PALETTE["card"], font=("Segoe UI", 10),
        )
        self.status_label.pack(side="right", padx=12)

        self.timer_label = tk.Label(
            controls_row, text="", fg=PALETTE["danger"], bg=PALETTE["card"],
            font=("Consolas", 13, "bold"),
        )
        self.timer_label.pack(side="right", padx=8)

        self.delete_after_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            controls_row, text="🧹 امسح الصوت بعد التفريغ الناجح", variable=self.delete_after_var,
        ).pack(side="left", padx=8)

        # ---------- أجزاء التسجيل ----------
        frame_chunks = ttk.LabelFrame(self.root, text="🎧 أجزاء التسجيل", style="Card.TLabelframe")
        frame_chunks.pack(fill="x", **pad)

        chunk_toolbar = ttk.Frame(frame_chunks, style="Card.TFrame")
        chunk_toolbar.pack(fill="x", padx=8, pady=6)

        select_all_btn = ttk.Button(
            chunk_toolbar, text="✅ تحديد الكل", command=self._select_all_chunks,
            style="Toolbar.TButton",
        )
        select_all_btn.pack(side="right", padx=3)
        _add_tooltip(select_all_btn, "تحديد كل الأجزاء المعروضة")

        deselect_btn = ttk.Button(
            chunk_toolbar, text="⬜ إلغاء التحديد", command=self._deselect_all_chunks,
            style="Toolbar.TButton",
        )
        deselect_btn.pack(side="right", padx=3)
        _add_tooltip(deselect_btn, "إلغاء تحديد كل الأجزاء")

        refresh_btn = ttk.Button(
            chunk_toolbar, text="🔄 تحديث القائمة", command=self._refresh_chunks,
            style="Toolbar.TButton",
        )
        refresh_btn.pack(side="right", padx=3)
        _add_tooltip(refresh_btn, "إعادة قراءة الأجزاء الموجودة على الديسك")

        # إجمالي الأجزاء المحددة دلوقتي (بيتحدّث لايف مع كل تحديد/إلغاء)
        self.selection_total_label = ttk.Label(
            chunk_toolbar, text="", style="Total.TLabel",
        )
        self.selection_total_label.pack(side="left", padx=6)

        chunks_container = ttk.Frame(frame_chunks, style="Card.TFrame")
        chunks_container.pack(fill="x", padx=8, pady=(0, 6))

        self._chunks_canvas = tk.Canvas(
            chunks_container, height=70, highlightthickness=0, bg=PALETTE["card"],
        )
        chunks_vsb = ttk.Scrollbar(chunks_container, orient="vertical", command=self._chunks_canvas.yview)
        self._chunks_inner = ttk.Frame(self._chunks_canvas, style="Card.TFrame")
        self._chunks_inner.bind(
            "<Configure>", lambda e: self._chunks_canvas.configure(scrollregion=self._chunks_canvas.bbox("all"))
        )
        self._chunks_canvas.create_window((0, 0), window=self._chunks_inner, anchor="nw")
        self._chunks_canvas.configure(yscrollcommand=chunks_vsb.set)
        self._chunks_canvas.pack(side="left", fill="both", expand=True)
        chunks_vsb.pack(side="right", fill="y")

        # ---------- أزرار المعالجة ----------
        frame_process = ttk.LabelFrame(self.root, text="📝 التفريغ والنوتس", style="Card.TLabelframe")
        frame_process.pack(fill="x", **pad)

        # التصميم: مجموعتين واضحتين بإطار ملوّن - محاضرة (أخضر، يمين) واجتماع
        # (أزرق، شمال). جوه كل مجموعة: زرار كبير للعملية الكاملة (تفريغ + نوتس)
        # وزرار أصغر للنوتس بس من تفريغ موجود. اللون ثابت للنوع في كل الأزرار.
        row_groups = ttk.Frame(frame_process, style="Card.TFrame")
        row_groups.pack(fill="x", padx=10, pady=(6, 4))
        row_groups.columnconfigure(0, weight=3, uniform="grp")
        row_groups.columnconfigure(1, weight=1, uniform="grp")
        row_groups.columnconfigure(2, weight=3, uniform="grp")

        def _make_group(col, color, color_dark, color_soft, color_soft_dark,
                        title, big_text, big_cmd, big_tip, small_text, small_cmd, small_tip,
                        padx):
            box = tk.Frame(
                row_groups, bg=PALETTE["card"],
                highlightthickness=2, highlightbackground=color, highlightcolor=color,
            )
            box.grid(row=0, column=col, sticky="nsew", padx=padx)
            tk.Label(
                box, text=title, bg=PALETTE["card"], fg=color,
                font=("Segoe UI", 10, "bold"), anchor="e",
            ).pack(fill="x", padx=8, pady=(4, 2))
            big = self._card_button(
                box, big_text, big_cmd, color, color_dark,
                font=("Segoe UI", 11, "bold"), pady=10,
            )
            big.pack(fill="x", padx=6, pady=(0, 4))
            _add_tooltip(big, big_tip)
            small = self._card_button(
                box, small_text, small_cmd, color_soft, color_soft_dark,
                font=("Segoe UI", 9, "bold"), padx=8, pady=6,
            )
            small.pack(fill="x", padx=6, pady=(0, 6))
            _add_tooltip(small, small_tip)
            return big, small

        self.btn_primary_lecture, btn_notes_only = _make_group(
            2, PALETTE["success"], PALETTE["success_dark"],
            PALETTE["success_soft"], PALETTE["success_soft_dark"],
            "🎓  محاضرة",
            "فرّغ + اشرح المحاضرة",
            lambda: self._start_processing(True, mode="lecture"),
            "Transcribe the selected chunks and turn them into organized lecture-style notes "
            "(headings, detail, full highlight boxes).",
            "اشرح المحاضرة (من التفريغ)",
            lambda: self._start_notes_only(mode="lecture"),
            "Turn the existing transcript into lecture-style notes, without transcribing new audio.",
            (4, 0),
        )

        self.btn_primary_meeting, btn_notes_only_meeting = _make_group(
            0, PALETTE["info"], PALETTE["info_dark"],
            PALETTE["info_soft"], PALETTE["info_soft_dark"],
            "🤝  اجتماع",
            "فرّغ + لخّص الاجتماع",
            lambda: self._start_processing(True, mode="meeting"),
            "Transcribe the selected chunks and turn them into a short meeting summary "
            "(recap, decisions, action items, dates) instead of a detailed lecture explanation.",
            "لخّص الاجتماع (من التفريغ)",
            lambda: self._start_notes_only(mode="meeting"),
            "Turn the existing transcript into a short meeting summary, without transcribing new audio.",
            (0, 4),
        )

        # تفريغ فقط: رمادي محايد في العمود اللي في النص لأنه بيخدم النوعين
        # (محاضرة واجتماع) - وكمان بيوفّر صف كامل من المساحة الرأسية.
        btn_transcribe = self._card_button(
            row_groups, "🎙\nفرّغ فقط",
            lambda: self._start_processing(False),
            PALETTE["neutral_bg"], "#4d4d4d",
            font=("Segoe UI", 10, "bold"), padx=6, pady=6,
        )
        btn_transcribe.grid(row=0, column=1, sticky="nsew", padx=4)
        _add_tooltip(btn_transcribe, "Transcribe the selected chunks to raw text only, without generating notes.")

        ttk.Separator(frame_process, orient="horizontal").pack(fill="x", padx=10, pady=4)

        # صف النتايج: لون رمادي هادي موحّد عشان ميتلخبطش مع أزرار المعالجة الملونة.
        default_app_name = _get_default_app_name(".md")
        GRAY, GRAY_DARK = "#8a8f98", PALETTE["text_muted"]

        row_view_notes = ttk.Frame(frame_process, style="Card.TFrame")
        row_view_notes.pack(fill="x", padx=10, pady=(2, 4))
        for i in range(4):
            row_view_notes.columnconfigure(i, weight=1, uniform="res")

        def _result_btn(col, text, cmd, tip, padx):
            b = self._card_button(
                row_view_notes, text, cmd, GRAY, GRAY_DARK,
                font=("Segoe UI", 9, "bold"), padx=6, pady=7,
            )
            b.grid(row=0, column=col, sticky="ew", padx=padx)
            _add_tooltip(b, tip)
            return b

        _result_btn(3, "📄  عرض النوتس هنا", self._show_notes_viewer,
                    "Open a preview window for the notes (with equations rendered) inside the app.", (3, 0))
        _result_btn(2, "📃  عرض التفريغ هنا", self._show_transcript_viewer,
                    "Open a preview window for the raw transcript text, with a one-click copy button.", 3)
        _result_btn(1, f"📂  افتح في {default_app_name}", self._open_markdown_file,
                    f"Open the Markdown file with your system's default app ({default_app_name}).", 3)
        _result_btn(0, "📑  احفظ النوتس PDF", self._export_notes_pdf,
                    "Save the notes as a PDF file (same look as the in-app preview, Arabic RTL supported).", (0, 3))

        # صف المسح والتراجع: زرار المسح الانتقائي على الشمال، وزرار
        # التراجع عن آخر تحديث اتنقل لليمين.
        row_undo = ttk.Frame(frame_process, style="Card.TFrame")
        row_undo.pack(fill="x", padx=10, pady=(2, 6))

        btn_delete = tk.Button(
            row_undo,
            text="🗑 مسح بيانات المحاضرة",
            command=self._open_delete_dialog,
            font=("Segoe UI", 9, "bold"),
            bg="#fdecea", fg=PALETTE["danger"],
            activebackground="#f8d7da", activeforeground=PALETTE["danger"],
            relief="solid", bd=1, highlightbackground=PALETTE["danger"],
            cursor="hand2", padx=12, pady=6,
        )
        btn_delete.pack(side="left")
        btn_delete.bind("<Enter>", lambda e: btn_delete.config(bg="#f8d7da"))
        btn_delete.bind("<Leave>", lambda e: btn_delete.config(bg="#fdecea"))
        _add_tooltip(btn_delete, "Selectively delete lecture files (recording audio / transcript / notes) — this is permanent.")

        btn_undo = tk.Button(
            row_undo,
            text="↩ تراجع عن آخر تحديث",
            command=self._undo_last_update,
            font=("Segoe UI", 9, "bold"),
            bg=PALETTE["warning_bg"], fg="#a15c00",
            activebackground="#ffe4b5", activeforeground="#a15c00",
            relief="solid", bd=1, highlightbackground=PALETTE["warning"],
            cursor="hand2", padx=12, pady=6,
        )
        btn_undo.pack(side="right")
        btn_undo.bind("<Enter>", lambda e: btn_undo.config(bg="#ffe4b5"))
        btn_undo.bind("<Leave>", lambda e: btn_undo.config(bg=PALETTE["warning_bg"]))
        _add_tooltip(btn_undo, "Undo the last update: remove the last notes section added, and set its related chunks back to \"transcribed\".")

        # الـ progress بقى في نفس صف المسح/التراجع (توفير مساحة رأسية للسجل)
        self.progress_label = ttk.Label(row_undo, text="", style="Muted.TLabel")
        self.progress_label.pack(side="right", padx=(8, 0))
        self.progress_bar = ttk.Progressbar(
            row_undo, mode="determinate",
            style="App.Horizontal.TProgressbar", length=260,
        )
        self.progress_bar.pack(side="right")

        self.btn_cancel_processing = tk.Button(
            row_undo,
            text="🛑 إلغاء",
            command=self._cancel_processing,
            font=("Segoe UI", 9, "bold"),
            bg="#fdecea", fg=PALETTE["danger"],
            activebackground="#f8d7da", activeforeground=PALETTE["danger"],
            relief="solid", bd=1, highlightbackground=PALETTE["danger"],
            cursor="hand2", padx=12, pady=5,
        )
        self.btn_cancel_processing.bind("<Enter>", lambda e: self.btn_cancel_processing.config(bg="#f8d7da") if self.btn_cancel_processing["state"] != "disabled" else None)
        self.btn_cancel_processing.bind("<Leave>", lambda e: self.btn_cancel_processing.config(bg="#fdecea") if self.btn_cancel_processing["state"] != "disabled" else None)
        # مخفي طول ما مفيش عملية شغالة - بيظهر بس وقت التفريغ/التلخيص
        _add_tooltip(self.btn_cancel_processing, "إلغاء فوري للعملية الحالية وحفظ ما تم إنجازه حتى الآن")

        # ---------- سجل الأحداث ----------
        frame_log = ttk.LabelFrame(self.root, text="📋 سجل الأحداث", style="Card.TLabelframe")
        frame_log.pack(fill="both", expand=True, **pad)

        row_log_toolbar = ttk.Frame(frame_log, style="Card.TFrame")
        row_log_toolbar.pack(fill="x", padx=8, pady=(6, 0))
        btn_copy_log = self._outline_button(
            row_log_toolbar, "📋 نسخ السجل", self._copy_log, PALETTE["text_muted"],
            padx=8, pady=3,
        )
        btn_copy_log.pack(side="left")
        _add_tooltip(btn_copy_log, "نسخ سجل الأحداث كامل (كنص سليم) للـ clipboard")

        self.log_box = scrolledtext.ScrolledText(
            frame_log, height=6, state="disabled", wrap="word",
            font=("Segoe UI", 11), bg=PALETTE["card"], fg=PALETTE["text"],
            relief="flat", padx=8, pady=6,
        )
        self.log_box.tag_configure("rtl_line", justify="right")
        self.log_box.pack(fill="both", expand=True, padx=8, pady=8)

        frame_paths = ttk.Frame(self.root, style="TFrame")
        frame_paths.pack(fill="x", padx=12, pady=(0, 6))
        ttk.Label(
            frame_paths,
            text=f"الصوت: {RECORD_FOLDER}   |   النص: {TRANSCRIPT_FOLDER}   |   الملخص: {MARKDOWN_FOLDER}",
            foreground=PALETTE["text_muted"], background=PALETTE["bg"],
            font=("Segoe UI", 8),
        ).pack(side="right")
        ttk.Label(
            frame_paths, text=f"v{APP_VERSION}",
            foreground=PALETTE["text_muted"], background=PALETTE["bg"],
            font=("Segoe UI", 8),
        ).pack(side="left")

    # ---------------------------------------------------------- BiDi log
    # الـ Text widget (على عكس Button/Label العادي) مش بيفسّر اتجاه
    # الفقرة (bidi) لوحده، فلو سطر فيه عربي وإنجليزي مع بعض (زي
    # "[HH:MM:SS] رسالة عربي...") بيتلخبط ترتيبه. عشان كده استخدام
    # python-bidi هنا بالذات (وبس هنا) هو الصح.
    @staticmethod
    def _bidi_display(text: str) -> str:
        try:
            isolated = _isolate_ltr_runs(text)
            return get_display(arabic_reshaper.reshape(isolated))
        except Exception:
            return text

    def _log(self, msg: str):
        self.log_box.configure(state="normal")
        timestamp = datetime.now().strftime("%H:%M:%S")
        raw_line = f"[{timestamp}] {msg}"
        # بنحتفظ بالنسخة الخام (قبل reshape/bidi) في قايمة منفصلة عشان
        # النسخ للـ clipboard يطلع نص سليم قابل للصق في أي مكان تاني -
        # النسخة المعروضة في الـ widget معاد ترتيبها بصريًا للعرض بس.
        self._log_plain_lines.append(raw_line)
        line = self._bidi_display(raw_line)
        self.log_box.insert("end", line + "\n", "rtl_line")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _log_threadsafe(self, msg: str):
        self.root.after(0, self._log, msg)

    def _copy_log(self):
        """بينسخ سجل الأحداث كامل (النسخة الخام قبل معالجة bidi، مش
        النسخة المعروضة اللي اتعاد ترتيبها بصريًا للعرض) للـ clipboard."""
        if not self._log_plain_lines:
            show_info("تنبيه", "سجل الأحداث فاضي، مفيش حاجة تتنسخ.")
            return
        content = "\n".join(self._log_plain_lines)
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self.root.update()  # عشان الـ clipboard يتحدث فعليًا حتى لو البرنامج اتقفل بعدها بسرعة
        self._log("📋 اتنسخ سجل الأحداث كامل.")

    def _progress_threadsafe(self, done: int, total: int, label: str = ""):
        def update():
            if total > 0:
                self.progress_bar["maximum"] = total
                self.progress_bar["value"] = done
                self.progress_label.config(text=f"{label} {done}/{total}")
            else:
                self.progress_bar["value"] = 0
                self.progress_label.config(text="")
        self.root.after(0, update)

    # ---------------------------------------------------------- Model settings
    def _show_feedback_dialog(self):
        evaluation.show_feedback_dialog(
            self.root, PALETTE, APP_VERSION,
            get_log=lambda: "\n".join(self._log_plain_lines),
        )

    def _show_model_settings_dialog(self):
        import first_run_setup
        # النافذة بتتفتح على طول بالقيم الموجودة فعلاً في الذاكرة
        # (_effective_config) - دي أصلاً محمّلة من ساعة ما البرنامج فتح
        # (فحص async في الخلفية وقت الإقلاع، سطر ~495)، فمفيش داعي
        # لأي فحص شبكة متزامن هنا يأخّر فتح النافذة كل مرة.
        #
        # بنطلق فحص تاني في الخلفية هنا كمان (غير متزامن، زي فحص
        # الإقلاع بالظبط) - مش عشان النافذة الحالية تستفيد بيه، بس عشان
        # لو فتحتها تاني بعد كده في نفس الجلسة تكون آخر نسخة اتحمّلت.
        # الحالة النادرة اللي محتاجة تأكيد فوري (عدّلت model_config.json
        # دلوقتي بنفسك وعايز تشوف الأثر على طول من غير ريستارت) - زرار
        # "🔄" صغير جوه النافذة نفسها تحت.
        threading.Thread(target=process_lecture.remote_config.refresh, daemon=True).start()

        self._build_model_settings_window(first_run_setup)

    def _build_model_settings_window(self, first_run_setup):
        win = tk.Toplevel(self.root)
        win.title("Model Settings")
        win.configure(bg=PALETTE["bg"])
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()
        # مرجع للنافذة دي عشان لو محتاجين نفك قفلها (grab) مؤقتًا وقت ما
        # نافذة تانية (زي "محتاج مفتاح") تتفتح فوقها - انظر
        # _prompt_for_missing_key_blocking لتفاصيل السبب.
        self._model_settings_win = win
        win.protocol("WM_DELETE_WINDOW", lambda: (setattr(self, "_model_settings_win", None), win.destroy()))

        WIDTH = 460

        # ---------- Header ----------
        header = tk.Frame(win, bg=PALETTE["accent"], width=WIDTH)
        header.pack(fill="x")
        header.pack_propagate(False)
        header.configure(height=64)
        tk.Label(
            header, text="⚙  Model Settings", bg=PALETTE["accent"], fg="white",
            font=("Segoe UI", 14, "bold"), anchor="w",
        ).pack(side="left", padx=20, pady=14)

        # زرار تحديث يدوي صغير (مش طوال الوقت محتاجه - الحالة النادرة
        # بس إنك عدّلت model_config.json على GitHub دلوقتي وعايز تتأكد
        # فورًا من غير ريستارت). دوسة بتعمل الفحص المتزامن اللي كان بياخد
        # وقت، بس هنا بقرار صريح من اليوزر وقت الدوسة نفسها، مش تلقائي
        # كل مرة تفتح النافذة.
        refresh_btn = tk.Label(
            header, text="🔄", font=("Segoe UI", 13),
            bg=PALETTE["accent"], fg="white", cursor="hand2",
        )
        refresh_btn.pack(side="right", padx=16)
        _add_tooltip(refresh_btn, "تحديث فوري من GitHub (نادرًا ما تحتاجه)")

        def _manual_refresh(event=None):
            refresh_btn.config(text="⏳", cursor="arrow")
            refresh_btn.unbind("<Button-1>")

            def worker():
                process_lecture.remote_config.refresh()
                self.root.after(0, _after_refresh)

            def _after_refresh():
                # أسهل وأضمن طريقة نضمن بيها إن كل الـ dropdowns اتبنت
                # من كتالوج طازة فعليًا، من غير ما نعقّد ونحاول نحدّث كل
                # عنصر مكانه - نقفل النافذة الحالية ونفتح نسخة جديدة
                # منها بنفس الكود العادي (_build_model_settings_window)
                # اللي أصلاً بيقرا من remote_config لحظيًا كل مرة.
                setattr(self, "_model_settings_win", None)
                win.destroy()
                self._build_model_settings_window(first_run_setup)

            threading.Thread(target=worker, daemon=True).start()

        refresh_btn.bind("<Button-1>", _manual_refresh)

        body = tk.Frame(win, bg=PALETTE["bg"])
        body.pack(fill="both", expand=True, padx=20, pady=(16, 8))

        tk.Label(
            body,
            text="Pick the model you prefer for each task. If it times out or "
                 "fails, the app automatically falls back to the other one for you.",
            bg=PALETTE["bg"], fg=PALETTE["text_muted"],
            font=("Segoe UI", 9), justify="left", wraplength=WIDTH - 40,
        ).pack(anchor="w", pady=(0, 14))

        def _provider_for_choice(choices_dict, key):
            """بترجع اسم المزوّد ("gemini"/"groq"/"nvidia") من مفتاح
            الاختيار، أو None لو الاختيار "auto" (مفيهوش مزوّد واحد محدد)."""
            entry = choices_dict.get(key)
            if not entry or entry[1] is None:
                return None
            return entry[1][0]

        def _add_choice_card(icon, title, subtitle, accent_color, choices_dict, current_key, on_change, last_used_getter=None, default_auto_provider=None):
            card = tk.Frame(
                body, bg=PALETTE["card"], highlightthickness=1,
                highlightbackground=PALETTE["border"], highlightcolor=PALETTE["border"],
            )
            card.pack(fill="x", pady=(0, 12))

            # colored accent strip on the left of the card
            strip = tk.Frame(card, bg=accent_color, width=5)
            strip.pack(side="left", fill="y")

            inner = tk.Frame(card, bg=PALETTE["card"])
            inner.pack(side="left", fill="both", expand=True, padx=16, pady=14)

            title_row = tk.Frame(inner, bg=PALETTE["card"])
            title_row.pack(fill="x", anchor="w")
            tk.Label(
                title_row, text=icon, bg=PALETTE["card"], fg=accent_color,
                font=("Segoe UI", 14),
            ).pack(side="left")
            tk.Label(
                title_row, text=title, bg=PALETTE["card"], fg=PALETTE["text"],
                font=("Segoe UI", 10, "bold"),
            ).pack(side="left", padx=(8, 0))

            tk.Label(
                inner, text=subtitle, bg=PALETTE["card"], fg=PALETTE["text_muted"],
                font=("Segoe UI", 8), justify="left",
            ).pack(anchor="w", pady=(2, 8))

            display_to_key = {v[0]: k for k, v in choices_dict.items()}
            var = tk.StringVar(value=choices_dict[current_key][0])

            # صف اللوجو + الـ dropdown جنب بعض. اللوجو بيتغيّر تلقائي حسب
            # المزوّد بتاع الاختيار الحالي (ولا بيظهر خالص لو الاختيار
            # "Auto" - مفيش مزوّد واحد محدد نعرضله لوجو).
            combo_row = tk.Frame(inner, bg=PALETTE["card"])
            combo_row.pack(anchor="w", fill="x")

            logo_label = tk.Label(combo_row, bg=PALETTE["card"])
            logo_label.pack(side="left", padx=(0, 6))

            def _refresh_logo(key):
                provider = _provider_for_choice(choices_dict, key)
                if provider is None:
                    # "Auto" - مفيش مزوّد واحد ثابت مختار يدويًا. بنفضّل
                    # نعرض لوجو آخر مزوّد نجح فعليًا في الجلسة الحالية
                    # (last_used_getter) لو موجود، وإلا بنعرض لوجو أول
                    # مزوّد في سلسلة الـ fallback الافتراضية
                    # (default_auto_provider - Groq للتفريغ، Gemini
                    # للتلخيص) عشان اللوجو يبان من غير ما يستنى أي تشغيل،
                    # لأنه فعليًا ده اللي هيتجرب الأول.
                    provider = (last_used_getter() if last_used_getter else None) or default_auto_provider
                    if provider is None:
                        logo_label.configure(image="", text="🔄", font=("Segoe UI", 11))
                        logo_label.image = None
                        return
                photo = first_run_setup._load_logo(
                    first_run_setup.PROVIDER_INFO.get(provider, {}).get("logo", ""), size=18,
                )
                if photo is None:
                    logo_label.configure(image="", text="🔄", font=("Segoe UI", 11))
                    logo_label.image = None
                else:
                    logo_label.configure(image=photo, text="")
                    logo_label.image = photo  # مرجع يمنع الـ garbage collection

            _refresh_logo(current_key)

            combo = ttk.Combobox(
                combo_row, textvariable=var, values=list(display_to_key.keys()),
                state="readonly", width=40, justify="left",
                style="Settings.TCombobox",
            )
            combo.pack(side="left", fill="x", expand=True)

            def _on_select(event):
                selected_key = display_to_key[var.get()]
                _refresh_logo(selected_key)
                on_change(selected_key)

            combo.bind("<<ComboboxSelected>>", _on_select)
            return var

        style = ttk.Style(win)
        style.configure("Settings.TCombobox", padding=6)

        # الكتالوج بقى ديناميكي (get_*_model_choices()) بدل قاموس ثابت -
        # بيتبنى لحظيًا من remote_config كل ما النافذة دي تتفتح، فأي موديل
        # اتضاف/اتشال/اتعطّل من model_config.json على GitHub بيظهر أو
        # يختفي من الـ dropdown هنا تلقائي من غير أي تعديل كود.
        transcribe_choices = process_lecture.get_transcribe_model_choices()
        summary_choices = process_lecture.get_summary_model_choices()

        # لو القيمة المحفوظة (.env) مفتاح قديم (legacy) من كتالوج ثابت
        # قديم، أو موديل اتشال خالص من model_config.json، لازم نترجمها
        # لمفتاح موجود فعلاً في الكتالوج الديناميكي الحالي قبل ما نبني
        # الكرت - وإلا KeyError وقت فتح النافذة.
        transcribe_current = process_lecture._normalize_choice_key(
            process_lecture.TRANSCRIBE_MODEL_CHOICE, transcribe_choices, process_lecture._LEGACY_TRANSCRIBE_KEYS,
        )
        summary_current = process_lecture._normalize_choice_key(
            process_lecture.SUMMARY_MODEL_CHOICE, summary_choices, process_lecture._LEGACY_SUMMARY_KEYS,
        )

        self._transcribe_model_var = _add_choice_card(
            "🎙", "Speech-to-Text Model", "Used to transcribe recorded audio into raw text.",
            PALETTE["info"],
            transcribe_choices,
            transcribe_current,
            self._on_transcribe_model_changed,
            last_used_getter=lambda: process_lecture.LAST_USED_TRANSCRIBE_PROVIDER,
            default_auto_provider="groq",  # أول مزوّد في سلسلة fallback التفريغ الافتراضية
        )

        self._summary_model_var = _add_choice_card(
            "🧠", "Summarization / Notes Model", "Used to turn the transcript into organized notes.",
            PALETTE["success"],
            summary_choices,
            summary_current,
            self._on_summary_model_changed,
            last_used_getter=lambda: process_lecture.LAST_USED_SUMMARY_PROVIDER,
            default_auto_provider="gemini",  # أول مزوّد في سلسلة fallback التلخيص الافتراضية
        )

        tk.Label(
            body,
            text="Changes apply and save instantly (to .env) — no restart needed.",
            bg=PALETTE["bg"], fg=PALETTE["text_muted"],
            font=("Segoe UI", 8, "italic"), justify="left", wraplength=WIDTH - 40,
        ).pack(anchor="w", pady=(2, 4))

        # ---------- فلو الموديلات (Auto) - "pill" chips مرقّمة ----------
        # كل موديل: دايرة رقم صلبة + pill بخلفية فاتحة من نفس لون المزوّد،
        # متوصلين بسهم، وبيلفّوا لسطر جديد تلقائي لو مش هيسعوا (مع علامة
        # "↳" صغيرة آخر السطر اللي اتقطع). ده مرسوم يدوي على Canvas (مش
        # Text) عشان نقدر نعمل شكل pill مستدير بخلفية لونية فعلية، مش
        # مجرد نص ملوّن. البيانات لحظيًا من process_lecture.get_model_flow_items().
        _PROVIDER_FLOW_COLOR = {
            "gemini": PALETTE["accent"], "groq": PALETTE["info"], "nvidia": PALETTE["success"],
        }

        def _tint_toward_white(hex_color: str, amount: float) -> str:
            """بيرجع نسخة أفتح من اللون (مخلوطة مع الأبيض) - amount من
            0 (نفس اللون) لـ 1 (أبيض تمامًا). مستخدمة لخلفية الـ pill
            الفاتحة من نفس درجة لون الدائرة الصلبة بتاعة الرقم."""
            hex_color = hex_color.lstrip("#")
            r, g, b = int(hex_color[0:2], 16), int(hex_color[2:4], 16), int(hex_color[4:6], 16)
            r = round(r + (255 - r) * amount)
            g = round(g + (255 - g) * amount)
            b = round(b + (255 - b) * amount)
            return f"#{r:02x}{g:02x}{b:02x}"

        def _rounded_rect(canvas: tk.Canvas, x1, y1, x2, y2, radius, **kwargs):
            r = min(radius, (x2 - x1) / 2, (y2 - y1) / 2)
            points = [
                x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
                x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
                x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
            ]
            return canvas.create_polygon(points, smooth=True, **kwargs)

        _CHIP_FONT = ("Segoe UI", 9, "bold")
        _NUM_FONT = ("Segoe UI", 8, "bold")
        _ARROW_FONT = ("Segoe UI", 11)
        _CIRCLE_D = 18
        _PILL_H = 24
        _PILL_PAD_L = _CIRCLE_D + 4   # مسافة النص جوه الـ pill بعد الدايرة
        _PILL_PAD_R = 12
        _ARROW_GAP = 6
        _ROW_GAP = 10

        def _build_flow_section(parent, icon: str, title: str) -> tk.Canvas:
            section = tk.Frame(parent, bg=PALETTE["bg"])
            section.pack(fill="x", pady=(4, 0))
            tk.Label(
                section, text=f"{icon} {title}",
                bg=PALETTE["bg"], fg=PALETTE["text_muted"],
                font=("Segoe UI", 8, "bold"), justify="left", anchor="w",
            ).pack(anchor="w")
            canvas = tk.Canvas(
                section, bg=PALETTE["bg"], bd=0, highlightthickness=0,
                height=_PILL_H + 4,  # هيتظبط فعليًا في _render_flow حسب عدد السطور
            )
            canvas.pack(fill="x", anchor="w", pady=(4, 0))
            return canvas

        flow_frame = tk.Frame(body, bg=PALETTE["bg"])
        flow_frame.pack(fill="x", pady=(8, 4))

        tk.Label(
            flow_frame, text="Current Auto fallback order:",
            bg=PALETTE["bg"], fg=PALETTE["text"],
            font=("Segoe UI", 8, "bold"), justify="left", anchor="w",
        ).pack(anchor="w", pady=(0, 2))

        transcribe_flow_canvas = _build_flow_section(flow_frame, "🎙", "Speech-to-Text")
        summary_flow_canvas = _build_flow_section(flow_frame, "🧠", "Summarization")

        def _render_flow(canvas: tk.Canvas, items: list) -> None:
            canvas.delete("all")
            canvas_width = canvas.winfo_width()
            if canvas_width <= 1:  # لسه مش متعروض فعليًا - استخدم عرض النافذة كتقدير
                canvas_width = WIDTH - 40

            if not items:
                canvas.create_text(
                    4, _PILL_H // 2 + 2, anchor="w",
                    text="⚠ No models available - check your API keys.",
                    fill=PALETTE["danger"], font=_CHIP_FONT,
                )
                canvas.configure(height=_PILL_H + 4)
                return

            measurer = tkfont.Font(font=_CHIP_FONT)
            num_measurer = tkfont.Font(font=_NUM_FONT)
            arrow_measurer = tkfont.Font(font=_ARROW_FONT)
            arrow_w = arrow_measurer.measure("→")

            # عرض كل شيب محسوب مرة واحدة الأول (pass مستقل) - عشان نقدر
            # نعمل lookahead: "هل العنصر الجاي هيسع بعد سهم جنب ده ولا
            # نلف سطر جديد؟" قبل ما نقرر نرسم سهم ولا علامة لفّ "↳".
            chip_widths = [
                _PILL_PAD_L + measurer.measure(label) + _PILL_PAD_R
                for _, label in items
            ]
            arrow_total = _ARROW_GAP * 2 + arrow_w

            start_x = 4
            x = start_x
            y = _PILL_H // 2 + 2

            for i, (provider, label) in enumerate(items):
                color = _PROVIDER_FLOW_COLOR.get(provider, PALETTE["text_muted"])
                pill_bg = _tint_toward_white(color, 0.86)
                chip_w = chip_widths[i]

                pill_top, pill_bottom = y - _PILL_H / 2, y + _PILL_H / 2
                _rounded_rect(
                    canvas, x, pill_top, x + chip_w, pill_bottom, radius=_PILL_H / 2,
                    fill=pill_bg, outline="",
                )
                circle_cx = x + _CIRCLE_D / 2 + 1
                canvas.create_oval(
                    circle_cx - _CIRCLE_D / 2, y - _CIRCLE_D / 2,
                    circle_cx + _CIRCLE_D / 2, y + _CIRCLE_D / 2,
                    fill=color, outline="",
                )
                canvas.create_text(circle_cx, y, text=str(i + 1), fill="#ffffff", font=_NUM_FONT)
                canvas.create_text(
                    x + _PILL_PAD_L, y, anchor="w", text=label,
                    fill=PALETTE["text"], font=_CHIP_FONT,
                )
                x += chip_w

                has_next = i < len(items) - 1
                if not has_next:
                    continue

                next_w = chip_widths[i + 1]
                if x + arrow_total + next_w <= canvas_width:
                    # العنصر الجاي هيسع بعد السهم في نفس السطر - ارسم سهم عادي.
                    canvas.create_text(
                        x + _ARROW_GAP, y, anchor="w", text="→",
                        fill=PALETTE["border"], font=_ARROW_FONT,
                    )
                    x += arrow_total
                else:
                    # مش هيسع - علامة لفّ بدل السهم (مش الاتنين مع بعض)، وننزل سطر جديد.
                    canvas.create_text(
                        x + 4, y, anchor="w", text="↳",
                        fill=PALETTE["border"], font=_ARROW_FONT,
                    )
                    y += _PILL_H + _ROW_GAP
                    x = start_x

            canvas.configure(height=int(y + _PILL_H / 2 + 4))

        def _refresh_flow_labels():
            _render_flow(transcribe_flow_canvas, process_lecture.get_model_flow_items("transcribe"))
            _render_flow(summary_flow_canvas, process_lecture.get_model_flow_items("summary"))

        # ملحوظة مهمة: من غير ما نستناها لحد ما كل الـ widgets (بما فيها
        # الـ footer تحت) تتبني والنافذة تتقاس مرة، عرض الـ canvas الفعلي
        # (اللي بناء عليه بنحسب اللفّ) بيكون لسه مش مستقر. فبنأجّل أول
        # نداء لحد نهاية بناء النافذة كلها، بعد أول win.update_idletasks()
        # شامل - مش هنا.
        self._refresh_model_flow_labels = _refresh_flow_labels

        footer = tk.Frame(win, bg=PALETTE["bg"])
        footer.pack(fill="x", padx=20, pady=(8, 18))

        keys_btn = self._outline_button(
            footer, "🔑 Manage API Keys", self._open_api_keys_manager, PALETTE["accent"],
        )
        keys_btn.pack(side="left")
        _add_tooltip(keys_btn, "Update or add API keys for Gemini, Groq, and NVIDIA.")

        def _close_model_settings():
            self._model_settings_win = None
            win.destroy()

        close_btn = self._card_button(
            footer, "Done", _close_model_settings, PALETTE["accent"], PALETTE["accent_dark"],
        )
        close_btn.pack(side="right")

        win.update_idletasks()
        # دلوقتي بس، بعد ما كل حاجة في النافذة اتبنت والـ layout استقر -
        # نحسب ارتفاع صفوف الـ flow الفعلي (وممكن يغيّر حجم النافذة
        # النهائي تحت، فده مقصود نفّذه قبل حساب w/h مباشرة).
        #
        # نداء مرتين عمدًا: لاحظنا فعليًا إن أول update_idletasks مش كفاية
        # لـ Text widget معقّد (الـ wrap بيتحسب بقياس قديم/غير مستقر لسه)،
        # ودورة تانية (idletasks + إعادة حساب) هي اللي بتدّي الارتفاع الصح.
        self._refresh_model_flow_labels()
        win.update_idletasks()
        self._refresh_model_flow_labels()
        win.update_idletasks()
        w = win.winfo_reqwidth() + 4
        h = win.winfo_reqheight() + 4
        x = self.root.winfo_x() + (self.root.winfo_width() - w) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - h) // 2
        screen_w, screen_h = win.winfo_screenwidth(), win.winfo_screenheight()
        x = max(0, min(x, screen_w - w))
        y = max(0, min(y, screen_h - h))
        win.geometry(f"{w}x{h}+{x}+{y}")

    def _required_provider_for_choice(self, choice_key: str, choices_dict: dict):
        """يرجع اسم المزوّد (provider) اللي الاختيار ده محتاجه، أو None
        لو Auto (مش محتاج تحقق من مفتاح معيّن)."""
        if choice_key == "auto":
            return None
        entry = choices_dict.get(choice_key)
        if not entry or not entry[1]:
            return None
        return entry[1][0]

    def _provider_key_configured(self, provider: str) -> bool:
        return bool({
            "gemini": process_lecture.GEMINI_API_KEY,
            "groq": process_lecture.GROQ_API_KEY,
            "nvidia": process_lecture.NVIDIA_API_KEY,
        }.get(provider, "").strip())

    def _prompt_for_missing_key_blocking(self, provider: str) -> bool:
        """بتفتح نافذة توجيه المفتاح وتستنى (modal) لحد ما تتقفل، وترجع
        True لو المستخدم حفظ مفتاح صالح، False لو لغى.

        لو النافذة دي بتتفتح من جوه نافذة "Model Settings" (اللي ماسكة
        قفل إدخال - grab - بالفعل)، لازم نفك القفل ده مؤقتًا الأول -
        نافذتين بيحاولوا ياخدوا القفل الحصري في نفس الوقت بيلخبطوا
        Tkinter ويخلوا النافذة التانية تتجمد نص رسم (تظهر جزء بس من
        محتواها، زي ما لو الأزرار اختفت). بعد ما اليوزر يخلص، بنرجّع
        القفل لنافذة Model Settings تاني لو لسه مفتوحة.
        """
        import first_run_setup

        model_settings_win = getattr(self, "_model_settings_win", None)
        had_grab = False
        if model_settings_win is not None and model_settings_win.winfo_exists():
            try:
                model_settings_win.grab_release()
                had_grab = True
            except tk.TclError:
                pass

        result = {"saved": False}

        def _on_done(saved):
            result["saved"] = saved

        # لو النافذة دي طالعة فوق Model Settings، خليها تتوسّط وتترتب
        # (transient) بالنسبة لها هي، مش للنافذة الرئيسية اللي وراها -
        # عشان الترتيب البصري يبقى منطقي (فوق النافذة اللي فتحتها فعليًا).
        parent_win = model_settings_win if (model_settings_win is not None and model_settings_win.winfo_exists()) else self.root
        dlg = first_run_setup.prompt_for_missing_key(parent_win, PALETTE, provider, on_done=_on_done)
        if dlg is not None:
            self.root.wait_window(dlg.win)

        if had_grab and model_settings_win.winfo_exists():
            try:
                model_settings_win.grab_set()
            except tk.TclError:
                pass

        return result["saved"]

    def _on_transcribe_model_changed(self, choice_key: str):
        transcribe_choices = process_lecture.get_transcribe_model_choices()
        provider = self._required_provider_for_choice(choice_key, transcribe_choices)
        if provider and not self._provider_key_configured(provider):
            saved = self._prompt_for_missing_key_blocking(provider)
            if not saved:
                # المستخدم لغى - نرجع الاختيار لـ Auto بدل ما يفضل عالق
                # على موديل مش شغال، ونحدّث شكل الـ dropdown نفسه كمان.
                choice_key = "auto"
                if hasattr(self, "_transcribe_model_var"):
                    self._transcribe_model_var.set(transcribe_choices["auto"][0])
                self._log("🎙 اتلغى - رجع موديل التفريغ لـ Auto.")

        process_lecture.set_transcribe_model_choice(choice_key)
        label = process_lecture.get_transcribe_model_choices().get(choice_key, (choice_key,))[0]
        self._log(f"🎙 موديل التفريغ اتغيّر لـ: {label}")
        if hasattr(self, "_refresh_model_flow_labels"):
            self._refresh_model_flow_labels()

    def _on_summary_model_changed(self, choice_key: str):
        summary_choices = process_lecture.get_summary_model_choices()
        provider = self._required_provider_for_choice(choice_key, summary_choices)
        if provider and not self._provider_key_configured(provider):
            saved = self._prompt_for_missing_key_blocking(provider)
            if not saved:
                choice_key = "auto"
                if hasattr(self, "_summary_model_var"):
                    self._summary_model_var.set(summary_choices["auto"][0])
                self._log("🧠 اتلغى - رجع موديل التلخيص لـ Auto.")

        process_lecture.set_summary_model_choice(choice_key)
        label = process_lecture.get_summary_model_choices().get(choice_key, (choice_key,))[0]
        self._log(f"🧠 موديل التلخيص اتغيّر لـ: {label}")
        if hasattr(self, "_refresh_model_flow_labels"):
            self._refresh_model_flow_labels()

    def _open_api_keys_manager(self):
        import first_run_setup
        parent_win = self._model_settings_win if (
            hasattr(self, "_model_settings_win") and self._model_settings_win and self._model_settings_win.winfo_exists()
        ) else self.root

        has_grab = False
        if hasattr(self, "_model_settings_win") and self._model_settings_win and self._model_settings_win.winfo_exists():
            try:
                self._model_settings_win.grab_release()
                has_grab = True
            except Exception:
                pass

        def _on_done(updated_providers):
            if has_grab and hasattr(self, "_model_settings_win") and self._model_settings_win and self._model_settings_win.winfo_exists():
                try:
                    self._model_settings_win.grab_set()
                except Exception:
                    pass
            self._refresh_api_status_label()
            if updated_providers:
                names = [p.capitalize() for p in updated_providers]
                self._log(f"✓ API key(s) updated successfully: {', '.join(names)}")
            if hasattr(self, "_model_settings_win") and self._model_settings_win and self._model_settings_win.winfo_exists():
                if hasattr(self, "_refresh_model_flow_labels"):
                    self._refresh_model_flow_labels()

        first_run_setup.show_keys_manager_dialog(parent_win, PALETTE, on_done=_on_done)

    # ---------------------------------------------------------- Lectures
    def _session_type_of(self, state: dict) -> str:
        """بترجع "meeting" أو "lecture" - الحقل الصريح state["session_type"]
        (بيتكتب وقت الإنشاء في _new_lecture_dialog/_meeting_session_dialog)
        لو موجود، وإلا بتستدل من وجود "meeting_domain" - حقل كان بيتسجل
        بس وقت إنشاء اجتماع من قبل ما session_type نفسه يتضاف أصلاً، فأي
        اجتماع قديم اتسجل قبل كده كان هيتعرض غلط كـ"محاضرة" من غير
        الاستدلال ده."""
        session_type = state.get("session_type")
        if session_type in ("meeting", "lecture"):
            return session_type
        if "meeting_domain" in state:
            return "meeting"
        return "lecture"

    def _display_for_lecture(self, lecture: str) -> str:
        """ترجع اسم المحاضرة مع أيقونة تميز نوعها (📚 محاضرة / 👥 اجتماع)."""
        if not lecture:
            return ""
        try:
            st = load_state(lecture)
            if self._session_type_of(st) == "meeting":
                return f"👥 {lecture}"
        except Exception:
            pass
        return f"📚 {lecture}"

    def _clean_lecture_name(self, display_name: str) -> str:
        """تستخرج الاسم الحقيقي للمحاضرة بدون أيقونة النوع."""
        if not display_name:
            return ""
        for prefix in ("📚 ", "👥 ", "🗣️ ", "📚", "👥", "🗣️"):
            if display_name.startswith(prefix):
                return display_name[len(prefix):].strip()
        return display_name.strip()

    def _set_lecture_filter(self, filter_key: str):
        if filter_key == self._lecture_filter:
            return
        self._lecture_filter = filter_key
        self._refresh_lecture_list()

    def _style_filter_chip(self, key: str, count: int, active: bool):
        labels = {
            "all": f"الكل ({count})",
            "lecture": f"📚 المحاضرات ({count})",
            "meeting": f"👥 الاجتماعات ({count})",
        }
        chip = self._filter_chips[key]
        chip.config(text=labels[key])
        if active:
            chip.config(bg=PALETTE["accent"], fg="white")
        else:
            chip.config(bg=PALETTE["card"], fg=PALETTE["text_muted"])

    def _refresh_lecture_list(self):
        lectures = list_existing_lectures()

        # نوع كل محاضرة بيتحسب مرة واحدة هنا بس (بدل ما _display_for_lecture
        # يعمل load_state مستقل لكل عنصر) - بنستخدم نفس النتيجة في بناء
        # القايمة المعروضة وفي حساب عدد الشرائح مع بعض.
        lecture_types: dict[str, str] = {}
        for lec in lectures:
            try:
                lecture_types[lec] = self._session_type_of(load_state(lec))
            except Exception:
                lecture_types[lec] = "lecture"

        counts = {"all": len(lectures), "lecture": 0, "meeting": 0}
        for t in lecture_types.values():
            counts[t] = counts.get(t, 0) + 1
        for key in ("all", "lecture", "meeting"):
            self._style_filter_chip(key, counts[key], active=(key == self._lecture_filter))

        if self._lecture_filter == "all":
            filtered = lectures
        else:
            filtered = [lec for lec in lectures if lecture_types[lec] == self._lecture_filter]

        icon = {"lecture": "📚", "meeting": "👥"}
        self._display_to_real_lecture = {
            f"{icon[lecture_types[lec]]} {lec}": lec for lec in filtered
        }
        display_values = list(self._display_to_real_lecture.keys())
        self.lecture_combo["values"] = display_values

        # عضوية الفحص هنا على "lectures" الكاملة (مش "filtered") عمدًا -
        # لو المحاضرة المفتوحة حاليًا مش مطابقة لفلتر جديد اخترته (مثلاً
        # فاتح محاضرة وبعدين دوست "👥 الاجتماعات")، تفضل هي المعروضة في
        # الكومبوبوكس زي ما هي من غير ما تتقفل أو تتغيّر - الفلتر بيضيّق
        # الخيارات المتاحة للاختيار بس، مش بيلمس الجلسة الشغالة فعليًا.
        curr_real = self._clean_lecture_name(self.lecture_var.get())
        if curr_real and curr_real in lectures:
            self.lecture_combo.set(self._display_for_lecture(curr_real))
        elif display_values:
            self.lecture_combo.current(0)

        self.current_lecture = self._clean_lecture_name(self.lecture_var.get()) or None
        self._refresh_chunks()

    def _on_lecture_change(self):
        self.current_lecture = self._clean_lecture_name(self.lecture_var.get()) or None
        self._refresh_chunks()

    def _rename_lecture_dialog(self):
        lecture = self.current_lecture
        if not lecture:
            show_warning("تنبيه", "اختار محاضرة/جلسة الأول.")
            return
        if self.recording:
            show_warning("تنبيه", "وقّف التسجيل الأول قبل ما تغيّر اسم المحاضرة.")
            return
        if self._processing:
            show_warning("تنبيه", "استنى العملية الشغالة (تفريغ/تلخيص) تخلص الأول.")
            return

        # نافذة بنفس طراز باقي نوافذ البرنامج (هيدر ملوّن + أزرار
        # _card_button/_outline_button) بدل simpledialog.askstring
        # الافتراضي اللي شكله مش متماشي مع باقي التصميم.
        win = tk.Toplevel(self.root)
        win.title("غيّر اسم المحاضرة")
        win.configure(bg=PALETTE["bg"])
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        WIDTH = 420
        header = tk.Frame(win, bg=PALETTE["accent"], width=WIDTH)
        header.pack(fill="x")
        header.pack_propagate(False)
        header.configure(height=56)
        tk.Label(
            header, text="✏  غيّر اسم المحاضرة", bg=PALETTE["accent"], fg="white",
            font=("Segoe UI", 13, "bold"), anchor="w",
        ).pack(side="left", padx=20, pady=12)

        body = tk.Frame(win, bg=PALETTE["bg"])
        body.pack(fill="x", padx=20, pady=(18, 6))

        ttk.Label(
            body, text="الاسم الجديد:", background=PALETTE["bg"],
            foreground=PALETTE["text"], font=("Segoe UI", 9, "bold"),
        ).pack(anchor="e")

        name_var = tk.StringVar(value=lecture)
        name_entry = ttk.Entry(body, textvariable=name_var, justify="right", font=("Segoe UI", 10))
        name_entry.pack(fill="x", pady=(6, 0))
        name_entry.focus_set()
        name_entry.select_range(0, "end")

        error_var = tk.StringVar(value="")
        error_label = ttk.Label(
            body, textvariable=error_var, background=PALETTE["bg"],
            foreground=PALETTE["danger"], font=("Segoe UI", 8, "bold"),
            justify="right", wraplength=WIDTH - 40,
        )
        error_label.pack(anchor="e", pady=(6, 0))

        footer = tk.Frame(win, bg=PALETTE["bg"])
        footer.pack(fill="x", padx=20, pady=(10, 18))

        def _confirm(event=None):
            new_name = name_var.get().strip()
            if not new_name:
                error_var.set("لازم تكتب اسم.")
                return

            new_clean = safe_name(new_name)
            existing = list_existing_lectures()
            if new_clean.lower() != lecture.lower() and new_clean in existing:
                error_var.set(f"فيه محاضرة بالاسم ده (\"{new_clean}\") موجودة بالفعل.")
                return

            win.destroy()
            threading.Thread(
                target=self._rename_lecture_worker, args=(lecture, new_clean), daemon=True,
            ).start()

        save_btn = self._card_button(
            footer, "✓ حفظ", _confirm, PALETTE["accent"], PALETTE["accent_dark"],
        )
        save_btn.pack(side="left")
        self._outline_button(footer, "إلغاء", win.destroy, PALETTE["text_muted"]).pack(side="right")

        name_entry.bind("<Return>", _confirm)
        win.bind("<Escape>", lambda e: win.destroy())

    def _rename_lecture_worker(self, old_lecture: str, new_name: str):
        final_name = old_lecture  # هيفضل زي ما هو لو فشلت العملية
        try:
            report = rename_lecture(old_lecture, new_name)
            final_name = report["new_name"]
            self._log_threadsafe(f"✓ اتغيّر اسم «{old_lecture}» لـ «{final_name}»")
        except RenameError as e:
            self._log_threadsafe(f"⚠ فشلت إعادة التسمية: {e}")
            self.root.after(0, lambda: show_error("فشلت إعادة التسمية", str(e)))
        except Exception as e:
            self._log_threadsafe(f"⚠ حصل خطأ غير متوقع أثناء إعادة التسمية: {e}")
        finally:
            def _after():
                # نختار المحاضرة بالاسم الجديد (مش نصفّر الاختيار زي ما
                # بيحصل في المسح الكامل) - المستخدم لسه شغال على نفس
                # المحاضرة، بس باسم مختلف. لو العملية فشلت، final_name
                # هيكون لسه الاسم القديم فمفيش تغيير فعلي هنا.
                if self._clean_lecture_name(self.lecture_var.get()) == old_lecture:
                    self.lecture_var.set(final_name)
                self._refresh_lecture_list()
                self._update_title()
            self.root.after(0, _after)

    def _new_lecture_dialog(self):
        """نقطة البداية الجديدة: شاشة اختيار بكارتين (محاضرة/اجتماع) -
        وبناءً على الاختيار، بتفتح الشاشة المخصصة المناسبة."""
        win = tk.Toplevel(self.root)
        win.title("جلسة جديدة")
        win.configure(bg=PALETTE["bg"])
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        WIDTH = 440
        header = tk.Frame(win, bg=PALETTE["accent"], width=WIDTH)
        header.pack(fill="x")
        header.pack_propagate(False)
        header.configure(height=52)
        tk.Label(
            header, text="✨  جلسة جديدة", bg=PALETTE["accent"], fg="white",
            font=("Segoe UI", 13, "bold"), anchor="e", justify="right",
        ).pack(fill="x", padx=20, pady=13)

        body = tk.Frame(win, bg=PALETTE["bg"])
        body.pack(fill="both", expand=True, padx=24, pady=24)

        ttk.Label(
            body, text="إيه نوع الجلسة اللي عايز تسجّلها؟", background=PALETTE["bg"],
            foreground=PALETTE["text"], font=("Segoe UI", 11, "bold"),
            justify="right", anchor="e",
        ).pack(fill="x", pady=(0, 18))

        # بدون fill="x": الفريم بياخد عرض محتواه بس (الكارتين + المسافة
        # بينهم)، وده اللي بيخلي pack يتوسّطه أفقيًا تلقائيًا جوه body
        # (السلوك الافتراضي). كان فيه fill="x" قبل كده، فالكارتين كانوا
        # بيتلزقوا بالكامل على يمين المساحة (side="right") وتفضل فجوة
        # فاضية ظاهرة على الشمال بس.
        cards_row = tk.Frame(body, bg=PALETTE["bg"])
        cards_row.pack()

        def _make_type_card(parent, icon, title, subtitle, color, color_dark, on_click):
            card = tk.Frame(parent, bg=color, cursor="hand2", width=180, height=170)
            card.pack_propagate(False)
            icon_lbl = tk.Label(card, text=icon, bg=color, fg="white", font=("Segoe UI", 34))
            icon_lbl.pack(pady=(26, 6))
            title_lbl = tk.Label(card, text=title, bg=color, fg="white", font=("Segoe UI", 13, "bold"))
            title_lbl.pack()
            sub_lbl = tk.Label(card, text=subtitle, bg=color, fg=_faded_white(color), font=("Segoe UI", 8))
            sub_lbl.pack(pady=(4, 0))

            widgets = (card, icon_lbl, title_lbl, sub_lbl)

            def _enter(_e=None):
                for w in widgets:
                    w.configure(bg=color_dark)

            def _leave(_e=None):
                for w in widgets:
                    w.configure(bg=color)

            for w in widgets:
                w.bind("<Enter>", _enter)
                w.bind("<Leave>", _leave)
                w.bind("<Button-1>", lambda _e: on_click())

            return card

        # ألوان الكروت دي متطابقة عمدًا مع ألوان زراير "فرّغ + اشرح
        # المحاضرة" (success/أخضر) و"فرّغ + لخّص الاجتماع" (info/أزرق) في
        # الشاشة الرئيسية - عشان اللون يبقى "هوية" ثابتة لنوع الجلسة في
        # كل البرنامج، مش بس في الشاشة دي.
        lecture_card = _make_type_card(
            cards_row, "📚", "محاضرة", "شرح وتعليم",
            PALETTE["success"], PALETTE["success_dark"],
            lambda: (win.destroy(), self._lecture_session_dialog()),
        )
        lecture_card.pack(side="right", padx=(10, 0))

        meeting_card = _make_type_card(
            cards_row, "🗣", "اجتماع", "نقاش وقرارات",
            PALETTE["info"], PALETTE["info_dark"],
            lambda: (win.destroy(), self._meeting_session_dialog()),
        )
        meeting_card.pack(side="right")

        win.update_idletasks()
        w, h = win.winfo_reqwidth() + 4, win.winfo_reqheight() + 4
        x = self.root.winfo_x() + (self.root.winfo_width() - w) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - h) // 2
        screen_w, screen_h = win.winfo_screenwidth(), win.winfo_screenheight()
        x = max(0, min(x, screen_w - w))
        y = max(0, min(y, screen_h - h))
        win.geometry(f"{w}x{h}+{x}+{y}")

    # أيقونة+لون+نص قصير لعرضهم كـ checkbox - النص الكامل الفعلي اللي
    # بيتبعت للموديل موجود في prompts._LECTURE_EXTRA_OPTIONS (مش هنا،
    # عشان ميتكررش في مكانين). الترتيب هنا لازم يطابق ترتيب الكروت في
    # prompts._LECTURE_EXTRA_OPTIONS بالظبط لكل مجال.
    _LECTURE_EXTRA_LABELS = {
        "برمجة/علوم حاسب": (
            ("✂", "#8e44ad", "انسخ أي كود/مثال برمجي بالظبط"),
            ("🎯", "#c0392b", "سؤال إنترفيو محتمل"),
        ),
        "هندسة": (
            ("📐", "#2980b9", "خطوات الحل/الاشتقاق كاملة"),
            ("💡", "#f1c40f", "تطبيقات عملية"),
            ("🎯", "#c0392b", "سؤال إنترفيو محتمل"),
        ),
        "طب": (
            ("🧪", "#16a085", "تفريق بين تشخيصات متشابهة"),
            ("💡", "#f1c40f", "مصادر مراجعة عامة"),
        ),
        "قانون": (
            ("📋", "#8e44ad", "استثناءات عن القاعدة العامة"),
            ("💡", "#f1c40f", "مجالات تطبيق عملي"),
        ),
        "إدارة أعمال": (
            ("📊", "#2980b9", "تفصيل كامل لأي Case Study"),
            ("💡", "#f1c40f", "أدوات/أطر عمل مرتبطة"),
        ),
        "لغات": (
            ("✍", "#16a085", "تصحيح أخطاء الأمثلة المكتوبة"),
            ("💡", "#f1c40f", "طرق تدريب وممارسة"),
        ),
        "رياضيات وعلوم": (
            ("📐", "#2980b9", "خطوات الحل/الإثبات كاملة"),
            ("💡", "#f1c40f", "تطبيقات في مجالات تانية"),
        ),
        "علوم إنسانية وتاريخ": (
            ("🔗", "#16a085", "روابط سبب-نتيجة صريحة"),
            ("💡", "#f1c40f", "مصادر وقراءات إضافية"),
        ),
    }

    def _lecture_session_dialog(self):
        """الشاشة القديمة بالظبط (اسم + مجال المحاضرة + خيارات التصحيح/
        الإضافات) - من غير أي تغيير في المحتوى، غير مصدر الفتح."""
        win = tk.Toplevel(self.root)
        win.title("محاضرة جديدة")
        win.configure(bg=PALETTE["bg"])
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        WIDTH = 420
        header = tk.Frame(win, bg=PALETTE["success"], width=WIDTH)
        header.pack(fill="x")
        header.pack_propagate(False)
        header.configure(height=52)
        header_inner = tk.Frame(header, bg=PALETTE["success"])
        header_inner.pack(fill="x", padx=20, pady=13)
        tk.Label(
            header_inner, text="📚  محاضرة جديدة", bg=PALETTE["success"], fg="white",
            font=("Segoe UI", 13, "bold"),
        ).pack(side="right")
        back_lbl = tk.Label(
            header_inner, text="← رجوع", bg=PALETTE["success"], fg=_faded_white(PALETTE["success"]),
            font=("Segoe UI", 9), cursor="hand2",
        )
        back_lbl.pack(side="left")
        back_lbl.bind("<Button-1>", lambda _e: (win.destroy(), self._new_lecture_dialog()))

        _win_pos = {}

        def _fit_window(recenter=True):
            """بتعيد حساب وضبط حجم النافذة على حسب المحتوى الفعلي دلوقتي
            (مش مرة واحدة بس وقت الفتح) - لازم تتنادى كل مرة محتوى body
            بيتغيّر (زي ظهور/اختفاء حقل "أخرى...") عشان النافذة تكبر/تصغر
            فعليًا بدل ما pack يضغط آخر حاجة اتعملها (الأزرار) جوه نفس
            الحجم القديم الثابت.
            recenter=False: بيحافظ على نفس x/y القديمة (يكبّر لتحت بس من
            غير ما يقفز في مكانه)."""
            win.update_idletasks()
            w, h = win.winfo_reqwidth() + 4, win.winfo_reqheight() + 4
            screen_w, screen_h = win.winfo_screenwidth(), win.winfo_screenheight()
            if recenter or "x" not in _win_pos:
                x = self.root.winfo_x() + (self.root.winfo_width() - w) // 2
                y = self.root.winfo_y() + (self.root.winfo_height() - h) // 2
            else:
                x, y = _win_pos["x"], _win_pos["y"]
            x = max(0, min(x, screen_w - w))
            y = max(0, min(y, screen_h - h))
            _win_pos["x"], _win_pos["y"] = x, y
            win.geometry(f"{w}x{h}+{x}+{y}")

        body = tk.Frame(win, bg=PALETTE["bg"])
        body.pack(fill="both", expand=True, padx=20, pady=(16, 8))

        ttk.Label(
            body, text="اسم المحاضرة أو الجلسة:", background=PALETTE["bg"],
            foreground=PALETTE["text"], font=("Segoe UI", 9, "bold"),
        ).pack(anchor="e")
        name_var = tk.StringVar()
        name_entry = ttk.Entry(body, textvariable=name_var, width=40, justify="right")
        name_entry.pack(anchor="e", fill="x", pady=(4, 14))
        name_entry.focus_set()

        ttk.Label(
            body, text="مجال المحاضرة (اختياري):", background=PALETTE["bg"],
            foreground=PALETTE["text"], font=("Segoe UI", 9, "bold"),
        ).pack(anchor="e")
        ttk.Label(
            body,
            text="بيساعد في تخصيص أسلوب وقواعد التلخيص لطبيعة مادتك تحديدًا "
                 "(مصطلحات، دقة الأرقام، صيغة المعادلات...إلخ).",
            background=PALETTE["bg"], foreground=PALETTE["text_muted"],
            font=("Segoe UI", 8), justify="right", wraplength=WIDTH - 40,
        ).pack(anchor="e", pady=(2, 6))

        # DEFAULT_SUBJECT_LABEL بقى key فعلي جوه SUBJECT_PROFILES نفسه
        # (مش حالة خاصة منفصلة زي الأول) - من غير الفلترة دي كان هيظهر
        # مرتين في القايمة (مرة كـ"افتراضي" في الأول، ومرة تانية من جوه
        # .keys()).
        subject_options = [process_lecture.DEFAULT_SUBJECT_LABEL] + [
            s for s in process_lecture.SUBJECT_PROFILES.keys()
            if s != process_lecture.DEFAULT_SUBJECT_LABEL
        ] + ["أخرى..."]
        subject_var = tk.StringVar(value=process_lecture.DEFAULT_SUBJECT_LABEL)
        subject_combo = ttk.Combobox(
            body, textvariable=subject_var, values=subject_options,
            state="readonly", width=38, justify="right",
        )
        subject_combo.pack(anchor="e", fill="x")

        other_var = tk.StringVar()
        other_entry = ttk.Entry(body, textvariable=other_var, width=40, justify="right")

        def _on_subject_changed(*_):
            if subject_var.get() == "أخرى...":
                other_entry.pack(anchor="e", fill="x", pady=(6, 0))
            else:
                other_entry.pack_forget()
            # النافذة resizable(False, False) بحجم ثابت اتحسب وقت الفتح -
            # لو ظهر الحقل ده بعد كده من غير ما نعيد حساب الحجم، مفيش
            # مساحة كافية للمحتوى الجديد، فـ pack بيضغط آخر حاجة اتعملها
            # (زرارين إنشاء/إلغاء) عشان يحشرها - وده اللي كان بيخلّيهم
            # يصغروا. _fit_window() (معرّفة تحت) بتكبّر/تصغّر النافذة
            # فعليًا بدل ما تسيب pack يضغط المحتوى.
            _fit_window(recenter=False)

        ttk.Separator(body, orient="horizontal").pack(fill="x", pady=(14, 10))

        # "صحّح المعلومات الغلط بوضوح" بقت صندوق أساسي دايمًا شغال (مش
        # اختياري بعد كده) - مفيش checkbox ليها هنا خالص. الباقي: 💬
        # (عام، اختياري، افتراضيًا False) + كروت خاصة بالمجال المختار
        # (افتراضيًا True - بتتغيّر تلقائي كل ما المجال يتغيّر).
        ttk.Label(
            body, text="خيارات إضافية للنوتس:", background=PALETTE["bg"],
            foreground=PALETTE["text"], font=("Segoe UI", 9, "bold"),
        ).pack(anchor="e")
        ttk.Label(
            body,
            text="كروت المجال مفعّلة افتراضيًا (قيمتها عالية ومخاطرها قليلة) "
                 "- اطفي أي واحد منها لو مش عايزه. \"إضافة من المدوّن\" "
                 "اختيارية ونادرًا ما بتظهر حتى لو مفعّلة.",
            background=PALETTE["bg"], foreground=PALETTE["text_muted"],
            font=("Segoe UI", 8), justify="right", wraplength=WIDTH - 40,
        ).pack(anchor="e", pady=(2, 8))

        additions_var = tk.BooleanVar(value=False)

        def _build_option_row(parent, var, icon, icon_color, text, tooltip=None):
            # الإيموجي بيتحط في Label منفصل (مش جوه نص الـ Checkbutton
            # نفسه) - Tkinter بيرندر إيموجي داخل نص الـ Checkbutton بشكل
            # مكسور أحيانًا على ويندوز، لكن جوه Label عادي بيشتغل تمام.
            row = tk.Frame(parent, bg=PALETTE["bg"])
            row.pack(fill="x", anchor="e", pady=(0, 6))
            check = tk.Checkbutton(
                row, variable=var, bg=PALETTE["bg"], activebackground=PALETTE["bg"],
                selectcolor=PALETTE["card"], cursor="hand2",
            )
            check.pack(side="right")
            icon_label = tk.Label(row, text=icon, bg=PALETTE["bg"], fg=icon_color, font=("Segoe UI", 12))
            icon_label.pack(side="right", padx=(0, 4))
            text_label = tk.Label(
                row, text=text, bg=PALETTE["bg"], fg=PALETTE["text"],
                font=("Segoe UI", 9), justify="right", anchor="e", wraplength=WIDTH - 80,
            )
            text_label.pack(side="right", fill="x", expand=True)
            if tooltip:
                for w in (check, icon_label, text_label):
                    _add_tooltip(w, tooltip)

        _build_option_row(
            body, additions_var, "💬", "#16a085",
            "اسمح بإضافات بسيطة ومفيدة من معرفة عامة",
            "بيضيف صندوق 💬 بس لو فيه معلومة قصيرة هتوضّح نقطة المحاضر "
            "فعليًا - مش حشو أو تكرار لحاجة اتقالت بالفعل.",
        )

        extra1_var = tk.BooleanVar(value=True)
        extra2_var = tk.BooleanVar(value=True)
        extra3_var = tk.BooleanVar(value=True)
        extras_frame = tk.Frame(body, bg=PALETTE["bg"])
        extras_frame.pack(fill="x")

        def _rebuild_lecture_extras(*_):
            for child in extras_frame.winfo_children():
                child.destroy()
            subject_key = (
                process_lecture.DEFAULT_SUBJECT_LABEL if subject_var.get() == process_lecture.DEFAULT_SUBJECT_LABEL
                else subject_var.get()
            )
            labels = self._LECTURE_EXTRA_LABELS.get(subject_key)
            if not labels:
                ttk.Label(
                    extras_frame, text="(مفيش كروت خاصة لمجال \"أخرى\")",
                    background=PALETTE["bg"], foreground=PALETTE["text_muted"],
                    font=("Segoe UI", 8), justify="right",
                ).pack(anchor="e")
            else:
                for var, (icon, icon_color, text) in zip((extra1_var, extra2_var, extra3_var), labels):
                    _build_option_row(extras_frame, var, icon, icon_color, text)
            _fit_window(recenter=False)

        subject_combo.bind("<<ComboboxSelected>>", lambda e: (_on_subject_changed(), _rebuild_lecture_extras()))
        _rebuild_lecture_extras()

        footer = tk.Frame(win, bg=PALETTE["bg"])
        footer.pack(fill="x", padx=20, pady=(14, 18))

        def _create():
            name = name_var.get().strip()
            if not name:
                messagebox.showwarning("تنبيه", "لازم تكتب اسم للمحاضرة/الجلسة.", parent=win)
                return

            chosen = subject_var.get()
            if chosen == "أخرى...":
                custom = other_var.get().strip()
                subject = custom if custom else ""
            elif chosen == process_lecture.DEFAULT_SUBJECT_LABEL:
                subject = ""  # الافتراضي = فاضي، عشان يفضل زي السلوك القديم بالظبط
            else:
                subject = chosen

            clean = safe_name(name)
            if is_reserved_lecture_name(clean):
                messagebox.showwarning(
                    "اسم غير مسموح",
                    f"الاسم \"{clean}\" محجوز لملفات النظام الداخلية.\nاختار اسم تاني.",
                    parent=win,
                )
                name_entry.focus_set()
                name_entry.selection_range(0, "end")
                return
            if clean in list_existing_lectures():
                open_existing = messagebox.askyesno(
                    "تنبيه",
                    f"توجد جلسة مسجلة بهذا الاسم بالفعل:\n\"{clean}\"\n\n"
                    "هل تريد فتح الجلسة الحالية ومتابعة العمل عليها؟\n\n"
                    "(اختر 'لا' للرجوع وتغيير الاسم)",
                    parent=win,
                )
                if not open_existing:
                    name_entry.focus_set()
                    name_entry.selection_range(0, "end")
                    return
                self.lecture_combo.set(self._display_for_lecture(clean))
                self._on_lecture_change()
                self._log(f"📂 تم فتح الجلسة الحالية: {clean}")
                win.destroy()
                return

            state = load_state(clean)
            state["session_type"] = "lecture"
            state["subject"] = subject
            state["enable_additions"] = additions_var.get()
            state["lecture_extra1"] = extra1_var.get()
            state["lecture_extra2"] = extra2_var.get()
            state["lecture_extra3"] = extra3_var.get()
            save_state(clean, state)

            self.lecture_var.set(clean)
            self._refresh_lecture_list()
            win.destroy()

        create_btn = self._card_button(
            footer, "✓ إنشاء", _create, PALETTE["accent"], PALETTE["accent_dark"],
        )
        create_btn.pack(side="left")
        self._outline_button(footer, "إلغاء", win.destroy, PALETTE["text_muted"]).pack(side="right")

        name_entry.bind("<Return>", lambda e: _create())

        _fit_window(recenter=True)

    # خيارات إضافية مختصرة لعرضها في الواجهة لكل مجال اجتماع - النص
    # الكامل المستخدم فعليًا جوه البرومبت موجود في prompts.py
    # (_MEETING_EXTRA_OPTIONS)؛ هنا بس تسميات قصيرة تتعرض كـ Checkbox.
    # (أيقونة، لون الأيقونة، النص) لكل خيار - بنفس أسلوب خيارات المحاضرة
    # (_build_option_row): أيقونة ملوّنة منفصلة عن النص بدل ما تتلزّق جواه،
    # عشان الشكل يبقى موحّد بين الشاشتين.
    _MEETING_EXTRA_LABELS = {
        "مشروع طلابي/تخرج": (
            ("💡", "#f1c40f", "اقتراحات (راجعها بنفسك)"),
            ("🔗", "#2980b9", "مشاريع مشابهة (راجعها بنفسك)"),
        ),
        "تقني/تطوير": (
            ("✂", "#8e44ad", "انسخ أي كود/Config بالظبط"),
            ("🔍", "#16a085", "حدد قرارات محتاجة مراجعة تقنية"),
        ),
        "عمل/شركة عام": (
            ("📊", "#2980b9", "افصل الاستراتيجي عن التشغيلي"),
            ("💰", "#e67e22", "وضّح أي طلبات ميزانية/موارد"),
        ),
        "عرض/متابعة": (
            ("🚧", "#c0392b", "اعرض الـ Blockers بس"),
            ("📈", "#16a085", "قارن بالتحديث السابق لو مذكور"),
        ),
    }

    def _meeting_session_dialog(self):
        win = tk.Toplevel(self.root)
        win.title("اجتماع جديد")
        win.configure(bg=PALETTE["bg"])
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        WIDTH = 440
        header = tk.Frame(win, bg=PALETTE["info"], width=WIDTH)
        header.pack(fill="x")
        header.pack_propagate(False)
        header.configure(height=52)
        header_inner = tk.Frame(header, bg=PALETTE["info"])
        header_inner.pack(fill="x", padx=20, pady=13)
        tk.Label(
            header_inner, text="👥  اجتماع جديد", bg=PALETTE["info"], fg="white",
            font=("Segoe UI", 13, "bold"),
        ).pack(side="right")
        back_lbl = tk.Label(
            header_inner, text="← رجوع", bg=PALETTE["info"], fg=_faded_white(PALETTE["info"]),
            font=("Segoe UI", 9), cursor="hand2",
        )
        back_lbl.pack(side="left")
        back_lbl.bind("<Button-1>", lambda _e: (win.destroy(), self._new_lecture_dialog()))

        # المحتوى بيكبر ديناميكيًا (كل "+ إضافة حاضر" بيضيف صف جديد) لحد
        # ما يتعدى طول الشاشة بكتير - فبدل ما نحسب حجم النافذة مرة واحدة
        # بس وقت الفتح (زي ما كان بيحصل قبل كده، وبيخلي زرار "إنشاء" يطلع
        # برّه حدود النافذة الظاهرة أول ما يتضاف حاضرين كتير)، المحتوى هنا
        # جوه Canvas قابل للتمرير بارتفاع أقصى ثابت، والـ footer (إنشاء/
        # إلغاء) ثابت تحت بره الـ scroll عشان يفضل متاح دايمًا.
        # padx=(0, 20) مش (20, 20): الـ 0 هنا يسيب الـ scrollbar ملاصق
        # لحافة النافذة الشمال تمامًا (بدل ما يطلع عايم بفجوة 20px زيه
        # زي باقي المحتوى - شكله كان غريب لأنه عنصر تحكم للنافذة كلها مش
        # جزء من النص). الـ 20 على اليمين لسه موجودة عشان تفضل متوافقة مع
        # هوامش الهيدر/الفوتر.
        body_outer = tk.Frame(win, bg=PALETTE["bg"])
        body_outer.pack(fill="both", expand=True, padx=(0, 20), pady=(16, 8))

        body_canvas = tk.Canvas(body_outer, bg=PALETTE["bg"], highlightthickness=0)
        body_scrollbar = ttk.Scrollbar(body_outer, orient="vertical", command=body_canvas.yview)
        body_canvas.configure(yscrollcommand=body_scrollbar.set)
        body_scrollbar.pack(side="left", fill="y")
        # padx=(6, 0) على الـ canvas نفسه: مسافة تنفّس بسيطة بين الـ
        # scrollbar والمحتوى (Entry/Label) من غير ما تبعد الـ scrollbar
        # عن حافة النافذة.
        body_canvas.pack(side="right", fill="both", expand=True, padx=(6, 0))

        body = tk.Frame(body_canvas, bg=PALETTE["bg"])
        body_window = body_canvas.create_window((0, 0), window=body, anchor="nw")

        def _on_body_configure(_e=None):
            body_canvas.configure(scrollregion=body_canvas.bbox("all"))

        def _on_canvas_configure(e):
            # الفريم الداخلي ياخد عرض الـ canvas بالظبط عشان العناصر
            # اللي جواه (زي fill="x") تتمدد صح.
            body_canvas.itemconfigure(body_window, width=e.width)

        body.bind("<Configure>", _on_body_configure)
        body_canvas.bind("<Configure>", _on_canvas_configure)

        def _on_mousewheel(e):
            body_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")

        # bind_all بدل bind عادي: MouseWheel بتتبعت للـ widget اللي تحت
        # الماوس فعليًا (زي Entry/Label جوه الفريم) مش للـ canvas نفسه، فلو
        # عملنا bind على الـ canvas بس مش هياخد الحدث أول ما الماوس يبقى
        # فوق أي عنصر جواه. بما إن النافذة دي modal (grab_set)، مفيش خطر
        # إنها تلخبط نوافذ تانية وهي مفتوحة - وبنشيل الربط فورًا لحظة ما
        # الـ canvas نفسه بيتدمر (أي مسار قفل: إنشاء/إلغاء/رجوع/X) عشان
        # الربط العام ده ميفضلش شغال على الـ canvas بعد ما يختفي.
        body_canvas.bind_all("<MouseWheel>", _on_mousewheel)
        body_canvas.bind("<Destroy>", lambda _e: body_canvas.unbind_all("<MouseWheel>"))

        ttk.Label(
            body, text="اسم الاجتماع:", background=PALETTE["bg"],
            foreground=PALETTE["text"], font=("Segoe UI", 9, "bold"),
        ).pack(anchor="e")
        name_var = tk.StringVar()
        name_entry = ttk.Entry(body, textvariable=name_var, width=40, justify="right")
        name_entry.pack(anchor="e", fill="x", pady=(4, 14))
        name_entry.focus_set()

        ttk.Label(
            body, text="مجال الاجتماع:", background=PALETTE["bg"],
            foreground=PALETTE["text"], font=("Segoe UI", 9, "bold"),
        ).pack(anchor="e")

        meeting_domains = list(process_lecture.MEETING_SUBJECT_PROFILES.keys()) + ["أخرى..."]
        domain_var = tk.StringVar(value=meeting_domains[0])
        domain_combo = ttk.Combobox(
            body, textvariable=domain_var, values=meeting_domains,
            state="readonly", width=38, justify="right",
        )
        domain_combo.pack(anchor="e", fill="x", pady=(4, 0))

        other_domain_var = tk.StringVar()
        other_domain_entry = ttk.Entry(body, textvariable=other_domain_var, width=40, justify="right")

        ttk.Separator(body, orient="horizontal").pack(fill="x", pady=(16, 10))

        ttk.Label(
            body, text="الحاضرين:", background=PALETTE["bg"],
            foreground=PALETTE["text"], font=("Segoe UI", 9, "bold"),
        ).pack(anchor="e", pady=(0, 8))

        attendees_frame = tk.Frame(body, bg=PALETTE["bg"])
        attendees_frame.pack(fill="x")
        attendee_rows = []  # [(name_var, role_var, is_host)]

        def _add_attendee_row(is_host: bool = False):
            row = tk.Frame(attendees_frame, bg=PALETTE["bg"])
            row.pack(fill="x", pady=(0, 6), before=add_btn_holder)

            label_text = "👤 المضيف/المسؤول الأساسي" if is_host else "👤 حاضر"
            ttk.Label(
                row, text=label_text, background=PALETTE["bg"],
                foreground=PALETTE["text"], font=("Segoe UI", 8, "bold"),
            ).pack(anchor="e")

            fields = tk.Frame(row, bg=PALETTE["bg"])
            fields.pack(fill="x", pady=(2, 0))
            role_var = tk.StringVar()
            role_entry = ttk.Entry(fields, textvariable=role_var, width=16, justify="right")
            role_entry.pack(side="left", padx=(0, 6))
            ttk.Label(fields, text="الدور:", background=PALETTE["bg"], foreground=PALETTE["text"]).pack(side="left")
            name_var2 = tk.StringVar()
            name_entry2 = ttk.Entry(fields, textvariable=name_var2, width=18, justify="right")
            name_entry2.pack(side="right", padx=(6, 0))
            ttk.Label(fields, text="الاسم:", background=PALETTE["bg"], foreground=PALETTE["text"]).pack(side="right")

            attendee_rows.append((name_var2, role_var, is_host))

        add_btn_holder = tk.Frame(attendees_frame, bg=PALETTE["bg"])
        add_btn_holder.pack(fill="x")

        _add_attendee_row(is_host=True)  # المضيف دايمًا أول صف، ثابت

        add_attendee_btn = self._outline_button(
            add_btn_holder, "+ إضافة حاضر",
            lambda: _add_attendee_row(is_host=False), PALETTE["accent"],
        )
        add_attendee_btn.pack(anchor="e", pady=(4, 0))

        ttk.Separator(body, orient="horizontal").pack(fill="x", pady=(16, 10))

        ttk.Label(
            body, text="خيارات إضافية (حسب المجال المختار):", background=PALETTE["bg"],
            foreground=PALETTE["text"], font=("Segoe UI", 9, "bold"),
        ).pack(anchor="e")

        extra1_var = tk.BooleanVar(value=False)
        extra2_var = tk.BooleanVar(value=False)
        extras_frame = tk.Frame(body, bg=PALETTE["bg"])
        extras_frame.pack(fill="x", pady=(6, 0))

        def _rebuild_extras(*_):
            for child in extras_frame.winfo_children():
                child.destroy()
            domain = domain_var.get()
            labels = self._MEETING_EXTRA_LABELS.get(domain)
            if not labels:
                ttk.Label(
                    extras_frame, text="(مفيش خيارات إضافية لمجال \"أخرى\")",
                    background=PALETTE["bg"], foreground=PALETTE["text_muted"],
                    font=("Segoe UI", 8), justify="right",
                ).pack(anchor="e")
                return
            for var, (icon, icon_color, text) in ((extra1_var, labels[0]), (extra2_var, labels[1])):
                row = tk.Frame(extras_frame, bg=PALETTE["bg"])
                row.pack(fill="x", anchor="e", pady=(0, 4))
                tk.Checkbutton(
                    row, variable=var, bg=PALETTE["bg"], activebackground=PALETTE["bg"],
                    selectcolor=PALETTE["card"], cursor="hand2",
                ).pack(side="right")
                # الأيقونة في Label منفصل عن النص (مش جوه نفس الـ Label) -
                # نفس أسلوب خيارات المحاضرة (_build_option_row) عشان
                # الشكل يبقى موحّد بين الشاشتين.
                tk.Label(
                    row, text=icon, bg=PALETTE["bg"], fg=icon_color, font=("Segoe UI", 12),
                ).pack(side="right", padx=(0, 4))
                tk.Label(
                    row, text=text, bg=PALETTE["bg"], fg=PALETTE["text"],
                    font=("Segoe UI", 9), justify="right", anchor="e",
                ).pack(side="right", fill="x", expand=True)

        def _on_domain_changed(*_):
            if domain_var.get() == "أخرى...":
                other_domain_entry.pack(anchor="e", fill="x", pady=(6, 0))
            else:
                other_domain_entry.pack_forget()
            _rebuild_extras()

        domain_combo.bind("<<ComboboxSelected>>", _on_domain_changed)
        _rebuild_extras()

        footer = tk.Frame(win, bg=PALETTE["bg"])
        footer.pack(fill="x", padx=20, pady=(14, 18))

        def _create():
            name = name_var.get().strip()
            if not name:
                messagebox.showwarning("تنبيه", "لازم تكتب اسم للاجتماع.", parent=win)
                return

            chosen_domain = domain_var.get()
            if chosen_domain == "أخرى...":
                custom = other_domain_var.get().strip()
                domain = custom if custom else ""
            else:
                domain = chosen_domain

            # نبني نص الحاضرين الجاهز للبرومبت: المضيف الأول دايمًا،
            # وبعده أي حاضرين إضافيين اتكتبوا (اسم و/أو دور، الاتنين
            # اختياريين، نص فاضي بالكامل بيتجاهل الصف كله).
            lines = []
            for name_v, role_v, is_host in attendee_rows:
                nm, rl = name_v.get().strip(), role_v.get().strip()
                if not nm and not rl:
                    continue
                prefix = "المضيف/المسؤول" if is_host else "حاضر"
                if nm and rl:
                    lines.append(f"{prefix}: {nm} ({rl})")
                elif nm:
                    lines.append(f"{prefix}: {nm}")
                else:
                    lines.append(f"{prefix}: (الدور بس) {rl}")
            attendees_context = "\n".join(lines)

            clean = safe_name(name)
            if is_reserved_lecture_name(clean):
                messagebox.showwarning(
                    "اسم غير مسموح",
                    f"الاسم \"{clean}\" محجوز لملفات النظام الداخلية.\nاختار اسم تاني.",
                    parent=win,
                )
                name_entry.focus_set()
                name_entry.selection_range(0, "end")
                return
            if clean in list_existing_lectures():
                open_existing = messagebox.askyesno(
                    "تنبيه",
                    f"توجد جلسة مسجلة بهذا الاسم بالفعل:\n\"{clean}\"\n\n"
                    "هل تريد فتح الجلسة الحالية ومتابعة العمل عليها؟\n\n"
                    "(اختر 'لا' للرجوع وتغيير الاسم)",
                    parent=win,
                )
                if not open_existing:
                    name_entry.focus_set()
                    name_entry.selection_range(0, "end")
                    return
                self.lecture_combo.set(self._display_for_lecture(clean))
                self._on_lecture_change()
                self._log(f"📂 تم فتح الجلسة الحالية: {clean}")
                win.destroy()
                return

            state = load_state(clean)
            state["session_type"] = "meeting"
            state["meeting_domain"] = domain
            state["attendees"] = attendees_context
            state["meeting_extra1"] = extra1_var.get()
            state["meeting_extra2"] = extra2_var.get()
            save_state(clean, state)

            self.lecture_var.set(clean)
            self._refresh_lecture_list()
            win.destroy()

        create_btn = self._card_button(
            footer, "✓ إنشاء", _create, PALETTE["accent"], PALETTE["accent_dark"],
        )
        create_btn.pack(side="left")
        self._outline_button(footer, "إلغاء", win.destroy, PALETTE["text_muted"]).pack(side="right")

        name_entry.bind("<Return>", lambda e: _create())

        # بنحسب ارتفاع المحتوى الطبيعي (body.winfo_reqheight) مستقل عن
        # ارتفاع الـ canvas نفسه - وبعدين نحدد ارتفاع الـ canvas الظاهر بحد
        # أقصى ثابت (MAX_BODY_HEIGHT): لو المحتوى أصغر منه بيتعرض كامل من
        # غير scroll خالص (زي الوضع الطبيعي لصف حاضر واحد بس)، ولو أكبر
        # (بعد ما اليوزر يضيف كذا حاضر) الـ scrollbar هو اللي بيكبر مش
        # النافذة - فزرار "إنشاء" يفضل متاح دايمًا بره الـ scroll.
        win.update_idletasks()
        body_canvas.configure(scrollregion=body_canvas.bbox("all"))
        MAX_BODY_HEIGHT = 380
        natural_h = body.winfo_reqheight()
        body_canvas.configure(height=min(natural_h, MAX_BODY_HEIGHT))

        win.update_idletasks()
        w, h = win.winfo_reqwidth() + 4, win.winfo_reqheight() + 4
        x = self.root.winfo_x() + (self.root.winfo_width() - w) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - h) // 2
        screen_w, screen_h = win.winfo_screenwidth(), win.winfo_screenheight()
        x = max(0, min(x, screen_w - w))
        y = max(0, min(y, screen_h - h))
        win.geometry(f"{w}x{h}+{x}+{y}")

    # ---------------------------------------------------------- Chunks panel
    def _refresh_chunks(self):
        for child in self._chunks_inner.winfo_children():
            child.destroy()
        self.chunk_vars.clear()

        lecture = self.current_lecture
        if not lecture:
            if hasattr(self, "session_type_badge"):
                self.session_type_badge.config(text="")
            self._update_selection_total()
            return

        state = load_state(lecture)
        if hasattr(self, "session_type_badge"):
            is_meeting = self._session_type_of(state) == "meeting"
            if is_meeting:
                self.session_type_badge.config(
                    text="👥 اجتماع", foreground=PALETTE["info"],
                )
            else:
                self.session_type_badge.config(
                    text="📚 محاضرة", foreground=PALETTE["success"],
                )
        active_path = getattr(self, "_active_recording_path", None)
        exclude = {active_path} if active_path is not None else None
        chunks = list_lecture_chunks(lecture, state, exclude_paths=exclude)
        # الملف اللي بيتسجل فيه دلوقتي فعليًا (لسه مفتوح) مستبعد تمامًا من
        # القايمة - مش نعرضه كـ"تالف"، لأنه أصلاً لسه ملقفلش ومفيش داعي
        # يظهر خالص لحد ما يتقفل ويتم تسجيله بشكل نهائي.
        if active_path is not None:
            chunks = [c for c in chunks if c["path"] != active_path]

        if not chunks:
            ttk.Label(
                self._chunks_inner, text="مفيش أجزاء صوت لسه لهذه المحاضرة.",
                style="Muted.TLabel",
            ).pack(anchor="e", padx=6, pady=6)
        else:
            for c in chunks:
                is_corrupted = c["corrupted"]
                # الملفات التالفة متتحددش أوتوماتيك حتى لو "متسجل بس" -
                # عشان اليوزر ميبعتهاش للتفريغ بالغلط من غير ما ياخد باله
                var = tk.BooleanVar(value=(c["status"] == "recorded" and not is_corrupted))
                var.trace_add("write", lambda *_: self._update_selection_total())
                self.chunk_vars[c["filename"]] = (
                    var, c["path"], c["duration_sec"], c["size_mb"], is_corrupted,
                )

                row = ttk.Frame(self._chunks_inner, style="Card.TFrame")
                row.pack(fill="x", anchor="e", pady=1)

                ttk.Label(
                    row, text=STATUS_LABELS[c["status"]],
                    foreground=STATUS_COLORS[c["status"]], background=PALETTE["card"],
                    width=16, anchor="w",
                ).pack(side="right", padx=6)

                duration_text = "⚠ مدة غير صالحة (ملف تالف)" if is_corrupted else _fmt_min_mb(
                    c["duration_sec"] / 60, c["size_mb"]
                )
                ttk.Label(
                    row, text=duration_text,
                    foreground=(PALETTE["danger"] if is_corrupted else PALETTE["text_muted"]),
                    background=PALETTE["card"],
                    width=26 if is_corrupted else 22, anchor="w",
                ).pack(side="right", padx=6)

                label_text = f"⚠ {c['filename']}" if is_corrupted else c["filename"]
                chk = ttk.Checkbutton(row, text=label_text, variable=var)
                chk.pack(side="right", padx=6, anchor="e")
                if is_corrupted:
                    _add_tooltip(
                        chk,
                        "جزء التسجيل ده اتقفل بشكل غير سليم وبيانات الصوت فيه ناقصة فعلاً وغير قابلة للاسترجاع.",
                    )

        summary = pending_summary(lecture, state, exclude_paths=exclude)
        if summary["count"] > 0:
            self.pending_badge.config(
                # النص كله إنجليزي بالكامل (مش خليط عربي/إنجليزي) عشان
                # ترتيب العرض مايتلخبطش جوه سياق RTL - راجع _fmt_min_mb
                text=(
                    f"⏳ Pending: {summary['count']} chunk(s) — "
                    f"{_fmt_min_mb(summary['total_minutes'], summary['total_mb'])}"
                )
            )
        else:
            self.pending_badge.config(text="")

        self._update_selection_total()

    def _update_selection_total(self):
        """بيحسب ويعرض إجمالي الدقايق والمساحة للأجزاء المحددة دلوقتي
        فقط (بغضّ النظر لو العملية اللي جاية هتفرّغ بس، تحوّل نوتس بس، أو
        الاتنين مع بعض) - عشان يبان دايمًا واضح إجمالي إيه اللي هيتعالج
        كوحدة واحدة قبل ما تضغط أي زرار."""
        if not hasattr(self, "selection_total_label"):
            return
        selected = [
            (dur, size) for var, _path, dur, size, _corrupted in self.chunk_vars.values() if var.get()
        ]
        if not selected:
            self.selection_total_label.config(text="مفيش أجزاء محددة")
            return
        total_minutes = sum(d for d, _ in selected) / 60
        total_mb = sum(s for _, s in selected)
        # النص كله إنجليزي بالكامل برضو، لنفس سبب شارة الأجزاء المعلقة فوق
        self.selection_total_label.config(
            text=f"📌 Selected: {len(selected)} chunk(s) — {_fmt_min_mb(total_minutes, total_mb)}"
        )

    def _select_all_chunks(self):
        for var, _path, _dur, _size, corrupted in self.chunk_vars.values():
            if not corrupted:  # مش بنحدد التالف تلقائي حتى بـ "تحديد الكل"
                var.set(True)

    def _deselect_all_chunks(self):
        for var, *_ in self.chunk_vars.values():
            var.set(False)

    def _get_selected_paths(self):
        return [path for var, path, *_ in self.chunk_vars.values() if var.get()]

    def _end_chars_for_selection(self, state: dict, selected_paths: list):
        """
        بيرجع أقصى نهاية نطاق (offset) في ملف الترانسكريبت التراكمي بتاع
        الأجزاء المحددة بس، عشان التلخيص يقف عند حدود التحديد بدل ما ياخد
        كل النص الجديد المتراكم زيادة عن المطلوب (خصوصًا مهم لما فيه نص
        قديم لسه مش متلخص من محاولات سابقة فشلت). لو مفيش تحديد أو مفيش
        بيانات مدى، بيرجع None (يعني "خد لحد آخر النص" - السلوك الافتراضي).
        """
        if not selected_paths:
            return None
        ranges = state.get("transcript_ranges", {})
        ends = [ranges[p.name][1] for p in selected_paths if p.name in ranges]
        return max(ends) if ends else None

    # ---------------------------------------------------------- Title / status badge
    def _update_title(self):
        """
        بيحدّث عنوان النافذة (اللي بيبان في شريط العنوان وفي الـ taskbar
        preview) عشان يعكس حالة التسجيل فورًا - نقطة حمراء ● وقت التسجيل
        الفعلي، وأيقونة ⏸ وقت الإيقاف المؤقت، من غير أي بادج. ده أبسط حل
        متوافق 100% مع ويندوز (تغيير أيقونة الـ exe نفسها وقت التشغيل مش
        مدعوم مباشرة من tkinter/ويندوز من غير مكتبات خارجية إضافية).
        """
        if getattr(self, "recording", False):
            status = "⏸ Paused" if getattr(self, "paused", False) else "🔴 Recording"
            self.root.title(f"{self.APP_NAME} — {status}")
        else:
            self.root.title(self.APP_NAME)

    # ---------------------------------------------------------- Recording
    def _toggle_recording(self):
        if not self.recording:
            self._start_recording()
        else:
            self._stop_recording()

    def _start_recording(self):
        lecture = self.current_lecture
        if not lecture:
            show_warning("تنبيه", "اختار أو أنشئ محاضرة/جلسة الأول.")
            return
        if (
            (self._capture_thread is not None and self._capture_thread.is_alive())
            or (self._write_thread is not None and self._write_thread.is_alive())
        ):
            show_warning("تنبيه", "التسجيل اللي فات لسه بيقفل ويحفظ آخر جزء - استنى ثواني.")
            return

        free_mb = check_disk_space_mb()
        if 0 <= free_mb < LOW_DISK_WARNING_MB:
            if not ask_yesno(
                "تحذير: مساحة قليلة",
                f"المساحة الفاضية على الديسك أقل من {LOW_DISK_WARNING_MB} ميجا "
                f"(المتاح دلوقتي: {free_mb:.0f} ميجا تقريباً).\n"
                "ده ممكن يوقف التسجيل فجأة لو خلصت المساحة أثناء جلسة طويلة.\n\n"
                "عايز تكمل برضو؟",
            ):
                return

        # بنوضّح من رقم الجزء هيكمل - لو فيه أجزاء متسجلة بالفعل لنفس
        # المحاضرة (من جلسة قبل كده اتقفلت)، التسجيل الجديد بيكمل الترقيم
        # تلقائي (مش بيبدأ من Part 01 تاني ولا بيكتب فوق حاجة قديمة)،
        # بس من غير ما نوضّح ده في رسالة التأكيد، سهل اليوزر يقلق إنه
        # هيفقد/يكتب فوق الأجزاء القديمة - خصوصًا لو اسم المحاضرة نفسه
        # فيه كلمة زي "part" وتدّي انطباع إنها بتتكلم عن ترقيم الأجزاء.
        next_part = _next_part_number(lecture)
        if next_part > 1:
            part_note = f"\n(فيه {next_part - 1} جزء متسجل بالفعل - التسجيل الجديد هيكمل من Part {next_part:02d}.)"
        else:
            part_note = ""

        if not ask_yesno(
            "تأكيد التسجيل",
            f"هتسجل على المحاضرة/الجلسة:\n\n« {_isolate_ltr_runs_label(lecture)} »{part_note}\n\nمتأكد إن ده صح؟",
        ):
            return

        stop_flag = threading.Event()
        audio_queue: "queue.Queue[np.ndarray]" = queue.Queue(maxsize=120)
        self.stop_flag = stop_flag
        self.audio_queue = audio_queue
        self.recording = True
        self.paused = False
        self._update_title()
        self.record_btn.config(text="⏹️  إيقاف التسجيل", bg=PALETTE["neutral_bg"])
        self.record_btn._normal_bg = PALETTE["neutral_bg"]
        self.status_label.config(text="🔴 بيسجّل الآن...", foreground=PALETTE["danger"])
        self.lecture_combo.config(state="disabled")
        self.rename_lecture_btn.config(fg=PALETTE["text_muted"], cursor="arrow")
        self.pause_btn.pack(side="right", padx=(0, 8))

        self._recording_start_time = time.monotonic()
        self._last_long_reminder_minutes = 0
        self._tick_timer()

        self._capture_thread = threading.Thread(
            target=self._capture_loop, args=(stop_flag, audio_queue), daemon=True
        )
        self._capture_thread.start()
        self._write_thread = threading.Thread(
            target=self._write_loop, args=(lecture, stop_flag, audio_queue), daemon=True
        )
        self._write_thread.start()

        self._log(f"بدأ التسجيل للمحاضرة/الجلسة: {lecture} (هيتقسم أوتوماتيك كل {CHUNK_MINUTES} min)")

    def _stop_recording(self, error_msg: str | None = None):
        if not self.recording and self.stop_flag.is_set():
            return
        self.stop_flag.set()
        self.recording = False
        self.paused = False
        self._pause_started_at = None
        self._update_title()
        self.record_btn.config(text="⏳ جاري الإيقاف...", state="disabled", bg=PALETTE["neutral_bg"])
        self.record_btn._normal_bg = PALETTE["neutral_bg"]
        if error_msg:
            self.status_label.config(text="⚠ توقف التسجيل بسبب خطأ في الحفظ", foreground=PALETTE["danger"])
        else:
            self.status_label.config(text="⏳ بيقفل ويضغط آخر جزء...", foreground=PALETTE["warning"])
        self.lecture_combo.config(state="disabled")
        self.rename_lecture_btn.config(fg=PALETTE["text_muted"], cursor="arrow")
        self.pause_btn.pack_forget()
        if not error_msg:
            self._log("جاري إيقاف التسجيل...")
        self._stop_timer()
        threading.Thread(
            target=self._wait_and_finish,
            args=(self._capture_thread, self._write_thread, error_msg),
            daemon=True,
        ).start()

    def _toggle_pause(self):
        if not self.recording:
            return
        self.paused = not self.paused
        self._update_title()
        if self.paused:
            self._pause_started_at = time.monotonic()
            self.pause_btn.config(text="▶️ استكمال")
            self.status_label.config(text="⏸ متوقف مؤقتاً...", foreground=PALETTE["warning"])
            self._log("⏸ اتوقف التسجيل مؤقتاً (استراحة).")
        else:
            # بنزوّد وقت البداية بقد مدة الاستراحة، عشان مدة الاستراحة
            # متتحسبش ضمن وقت التسجيل الفعلي في العداد - من غير كده العداد
            # كان بيفضل يعد طول وقت الـ pause وكأن التسجيل مستمر عادي.
            if self._pause_started_at is not None and self._recording_start_time is not None:
                pause_duration = time.monotonic() - self._pause_started_at
                self._recording_start_time += pause_duration
            self._pause_started_at = None
            self.pause_btn.config(text="⏸ إيقاف مؤقت")
            self.status_label.config(text="🔴 بيسجّل الآن...", foreground=PALETTE["danger"])
            self._log("▶️ استكمل التسجيل بعد الاستراحة.")

    def _wait_and_finish(self, capture_thread=None, write_thread=None, error_msg: str | None = None):
        if capture_thread is not None and capture_thread.is_alive():
            capture_thread.join(timeout=5.0)
        if write_thread is not None and write_thread.is_alive():
            write_thread.join()

        def _restore_ui():
            self.record_btn.config(
                text="▶️  ابدأ التسجيل", state="normal", bg=PALETTE["danger"]
            )
            self.record_btn._normal_bg = PALETTE["danger"]
            self.lecture_combo.config(state="readonly")
            self.rename_lecture_btn.config(fg=PALETTE["text"], cursor="hand2")
            if error_msg:
                self.status_label.config(text="⚠ توقف التسجيل بسبب خطأ", foreground=PALETTE["danger"])
                show_error("توقف التسجيل", f"حصلت مشكلة أثناء حفظ التسجيل واتوقف لحماية بياناتك:\n{error_msg}")
            else:
                self.status_label.config(text="✅ جاهز", foreground=PALETTE["text_muted"])
                self._log("✅ التسجيل اتوقف وكل الأجزاء اتضغطت.")
            self._refresh_chunks()
            _beep()

        self.root.after(0, _restore_ui)

    # ---------------------------------------------------------- Live timer
    def _tick_timer(self):
        if not self.recording or self._recording_start_time is None:
            return

        if self.paused:
            # العداد بيتجمّد وقت الاستراحة (العدد نفسه مش بيتغيّر) - بنكمل
            # نجدول tick تاني بس عشان لما اليوزر يكمل التسجيل يرجع يعد
            # عادي من غير ما نحتاج نبدأ التايمر تاني يدوي.
            self._elapsed_timer_job = self.root.after(1000, self._tick_timer)
            return

        elapsed = int(time.monotonic() - self._recording_start_time)
        hours, rem = divmod(elapsed, 3600)
        minutes, seconds = divmod(rem, 60)
        if hours > 0:
            text = f"⏱ {hours:02d}:{minutes:02d}:{seconds:02d}"
        else:
            text = f"⏱ {minutes:02d}:{seconds:02d}"
        self.timer_label.config(text=text)

        elapsed_minutes = elapsed // 60
        if (
            elapsed_minutes > 0
            and elapsed_minutes % LONG_RECORDING_REMINDER_MINUTES == 0
            and elapsed_minutes != self._last_long_reminder_minutes
        ):
            self._last_long_reminder_minutes = elapsed_minutes
            _beep()
            self._log(f"⏰ تذكير: التسجيل شغال من {elapsed_minutes // 60} ساعة تقريباً وما زال مستمرًا.")

        self._elapsed_timer_job = self.root.after(1000, self._tick_timer)

    def _stop_timer(self):
        if self._elapsed_timer_job is not None:
            self.root.after_cancel(self._elapsed_timer_job)
            self._elapsed_timer_job = None
        self._recording_start_time = None
        self.timer_label.config(text="")

    def _capture_loop(self, stop_flag=None, audio_queue=None):
        """
        بيلقط صوت النظام باستمرار، وكل ثانية (كل ما بيسجل numframes=SAMPLE_RATE
        وده بياخد ~ثانية) بيتأكد إن جهاز الإخراج الافتراضي لسه هو نفسه اللي
        بيسجل منه. لو الجهاز اتغيّر (سماعة راس اتفصلت/اتوصلت وبقت هي الافتراضية)
        بيقفل الـ recorder القديم بأمان ويفتح واحد جديد على الجهاز الجديد،
        من غير ما يوقف التسجيل كله أو يسيب فجوة صامتة تفضل من غير ما حد يلاحظ.
        """
        if stop_flag is None:
            stop_flag = self.stop_flag
        if audio_queue is None:
            audio_queue = self.audio_queue

        current_device_name = None
        mic = None
        recorder_ctx = None

        def _open_recorder_for_current_device():
            nonlocal current_device_name
            speaker = sc.default_speaker()
            new_mic = sc.get_microphone(id=str(speaker.name), include_loopback=True)
            ctx = new_mic.recorder(samplerate=SAMPLE_RATE, channels=1)
            recorder = ctx.__enter__()
            current_device_name = speaker.name
            return ctx, recorder

        try:
            recorder_ctx, mic = _open_recorder_for_current_device()
            self._log_threadsafe(f"{_device_type_emoji(current_device_name)} بيسجل من: {current_device_name}")

            while not stop_flag.is_set():
                # چيك خفيف كل دورة (~ثانية) - هل جهاز الإخراج الافتراضي اتغيّر؟
                try:
                    live_device_name = sc.default_speaker().name
                except Exception:
                    live_device_name = current_device_name  # فشل القراءة، نكمل بنفس الجهاز

                if live_device_name != current_device_name:
                    self._log_threadsafe(
                        f"⚠ جهاز الصوت الافتراضي اتغيّر ({current_device_name} ← {live_device_name})"
                        " - بيبدّل تلقائي من غير ما يوقف التسجيل"
                    )
                    try:
                        recorder_ctx.__exit__(None, None, None)
                    except Exception:
                        pass
                    try:
                        recorder_ctx, mic = _open_recorder_for_current_device()
                        self._log_threadsafe(f"{_device_type_emoji(current_device_name)} اتبدل ويسجل دلوقتي من: {current_device_name}")
                    except Exception as e:
                        self._log_threadsafe(f"⚠ فشل التبديل للجهاز الجديد: {e} - بيحاول تاني")
                        time.sleep(1)
                        continue

                try:
                    data = mic.record(numframes=SAMPLE_RATE)
                    if stop_flag.is_set():
                        break
                    # وقت الإيقاف المؤقت، بنكمل نلقط من الجهاز (عشان نفضل
                    # نراقب تغيير الجهاز الافتراضي) بس مش بنحط في الكيو
                    # اللي بيتكتب فعلياً في الملف - يعني مفيش صوت استراحة
                    # بيتسجل، ومفيش فجوة صامتة تتكتب بدالها.
                    if not self.paused:
                        try:
                            audio_queue.put(data.flatten().astype(np.float32), timeout=1.0)
                        except queue.Full:
                            pass
                except Exception as e:
                    if stop_flag.is_set():
                        break
                    # الجهاز الحالي فشل فجأة (اتقفل/اتفصل) - حاول تعيد الاتصال
                    # بالـ default الحالي بدل ما التسجيل يقف بصمت
                    self._log_threadsafe(f"⚠ انقطاع مؤقت في التقاط الصوت ({e}) - بيحاول يعيد الاتصال")
                    try:
                        recorder_ctx.__exit__(None, None, None)
                    except Exception:
                        pass
                    time.sleep(0.5)
                    if stop_flag.is_set():
                        break
                    try:
                        recorder_ctx, mic = _open_recorder_for_current_device()
                        self._log_threadsafe(f"{_device_type_emoji(current_device_name)} رجع يسجل من: {current_device_name}")
                    except Exception as e2:
                        self._log_threadsafe(f"⚠ لسه مش قادر يوصل لجهاز صوت: {e2}")
                        time.sleep(1)
        except Exception as e:
            self._log_threadsafe(f"⚠ خطأ في التقاط الصوت: {e}")
            stop_flag.set()
            if self.recording:
                self.root.after(0, self._stop_recording, f"خطأ في جهاز الالتقاط: {e}")
        finally:
            if recorder_ctx is not None:
                try:
                    recorder_ctx.__exit__(None, None, None)
                except Exception:
                    pass

    def _compress_chunk_background(self, flac_path):
        if ffmpeg_available():
            new_path = compress_to_opus(flac_path)
            self._log_threadsafe(f"تم ضغط جزء: {new_path.name}")
        else:
            self._log_threadsafe(f"ffmpeg مش متثبت، {flac_path.name} هيفضل FLAC. ثبّته بـ: winget install ffmpeg")
        self.root.after(0, self._refresh_chunks)

    def _write_loop(self, lecture: str, stop_flag=None, audio_queue=None):
        if stop_flag is None:
            stop_flag = self.stop_flag
        if audio_queue is None:
            audio_queue = self.audio_queue

        chunk_frames_limit = SAMPLE_RATE * 60 * CHUNK_MINUTES

        # رقم الجزء (Part N) بيتحسب من أعلى رقم موجود بالفعل لنفس المحاضرة
        # + 1 (مش من الصفر)، عشان لو المستخدم وقف وسجل تاني بعدين، الترقيم
        # يكمل تسلسلي وميبوظش أو يتكرر مع أجزاء قديمة.
        next_part = _next_part_number(lecture)

        def new_path():
            nonlocal next_part
            n = next_part
            next_part += 1
            return RECORD_FOLDER / f"{lecture}__Part {n:02d}.flac"

        current_path = new_path()
        # الملف ده لسه مفتوح وبيتكتب فيه دلوقتي - لازم نستثنيه من قايمة
        # الأجزاء في الواجهة، وإلا sf.info() هيقرا header غير مكتمل ويظهره
        # غلط كـ"ملف تالف" لحد ما يتقفل فعليًا.
        self._active_recording_path = current_path
        frames_written = 0
        self._log_threadsafe(f"التسجيل هيتحفظ في: {current_path.name}")

        f = None
        write_error = None
        try:
            f = sf.SoundFile(str(current_path), mode="w", samplerate=SAMPLE_RATE, channels=1, format="FLAC")
            while not stop_flag.is_set() or not audio_queue.empty():
                try:
                    chunk = audio_queue.get(timeout=1)
                except queue.Empty:
                    continue

                f.write(chunk)
                frames_written += len(chunk)
                try:
                    f.flush()
                except Exception:
                    pass

                if frames_written >= chunk_frames_limit and not stop_flag.is_set():
                    f.close()
                    f = None
                    threading.Thread(target=self._compress_chunk_background, args=(current_path,), daemon=True).start()
                    current_path = new_path()
                    self._active_recording_path = current_path
                    frames_written = 0
                    self._log_threadsafe(f"جزء جديد بدأ (بعد {CHUNK_MINUTES} min): {current_path.name}")
                    f = sf.SoundFile(str(current_path), mode="w", samplerate=SAMPLE_RATE, channels=1, format="FLAC")

        except Exception as e:
            write_error = str(e)
            self._log_threadsafe(f"⚠ مشكلة في حفظ التسجيل: {e}")
            stop_flag.set()
            if self.recording:
                self.root.after(0, self._stop_recording, write_error)
        finally:
            # لازم نتأكد من قفل الملف دايماً حتى لو حصل استثناء نص الكتابة
            # (زي امتلاء الديسك) - وإلا الملف بيفضل مقفول من نظام التشغيل
            # ومينفعش يتضغط أو يتفرّغ بعد كده من غير إعادة تشغيل البرنامج.
            if f is not None:
                try:
                    f.close()
                except Exception:
                    pass
            self._active_recording_path = None
            if current_path.exists() and current_path.stat().st_size > 0:
                self._compress_chunk_background(current_path)

    # ---------------------------------------------------------- Process
    def _start_processing(self, explain: bool, mode: str = "lecture"):
        # فحص model_config.json من بعيد قبل كل عملية فرّغ/لخّص - في
        # ثريد منفصل (async) عشان الزرار يحس إنه بدأ فورًا، مش واقف
        # مستني الشبكة. لو السلسلة اتغيّرت على GitHub، أول موديل يتجرب
        # جوه process_lecture فعليًا بياخدها (بما إن القراءة بتحصل لحظة
        # الاستخدام، مش محفوظة من الفحص ده).
        self._refresh_remote_config_async()
        lecture = self.current_lecture
        if not lecture:
            show_warning("تنبيه", "اختار محاضرة/جلسة الأول.")
            return
        if self.recording:
            show_warning("تنبيه", "وقّف التسجيل الأول قبل ما تبدأ التفريغ.")
            return
        if self._processing or (self._processing_thread is not None and self._processing_thread.is_alive()):
            show_warning("تنبيه", "فيه عملية تفريغ/تلخيص شغالة أو جاري إلغاؤها بالفعل - استنى تخلص الأول.")
            return

        selected = self._get_selected_paths()
        if not selected:
            show_info("تنبيه", "مفيش أجزاء محددة. حدد جزء واحد على الأقل من القائمة.")
            return

        # نفصّل الملفات السليمة عن التالفة (مدة غير منطقية بسبب header
        # فاسد) - التالفة بتتستبعد من الإجمالي والمعالجة تلقائيًا، ولازم
        # اليوزر ياخد باله منها صراحة قبل ما يكمل، مش تتجمع بصمت مع رقم
        # مدة حقيقي وتبوظ كل الحسابات (تقدير التوكينز/التحذيرات) زي قبل.
        durations = {p: audio_duration_minutes_safe(p) for p in selected}
        corrupted = [p for p, d in durations.items() if d is None]
        clean = [p for p in selected if p not in corrupted]

        if corrupted:
            names = "\n".join(f"  • {p.name}" for p in corrupted)
            if not ask_yesno(
                "⚠ ملفات تالفة في التحديد",
                f"{len(corrupted)} ملف من المحدد مدته غير منطقية "
                f"(اتقفل بشكل غير سليم وبيانات الصوت فيه ناقصة وغير قابلة للاسترجاع):\n\n"
                f"{names}\n\n"
                f"هيتم تجاهل الملفات دي والاستمرار بالباقي بس ({len(clean)} ملف). تكمل؟",
            ):
                return
            if not clean:
                show_info("تنبيه", "كل الملفات المحددة تالفة، مفيش حاجة تتعالج.")
                return

        total_minutes = sum(durations[p] for p in clean)
        total_mb = sum(p.stat().st_size for p in clean) / (1024 * 1024)
        action_desc = "التفريغ والتحويل لنوتس (كعملية واحدة مجمّعة)" if explain else "التفريغ فقط"
        warn = ""
        if len(clean) > 3 or total_minutes > 45:
            warn = "\n\n⚠ ده عدد/مدة كبيرة نسبياً، هياخد وقت ويستهلك استدعاءات API أكتر."

        # تقدير تقريبي بس (مش دقيق) لحجم النص المتوقع - مبني على معدل
        # كلام تقريبي (~130 كلمة/دقيقة عربي) عشان يديك فكرة عامة قبل
        # الموافقة، مش رقم مضمون من المزوّد.
        est_chars = int(total_minutes * 130 * 5.5)  # ~5.5 حرف/كلمة تقريبًا
        est_tokens = process_lecture.estimate_tokens_for_chars(est_chars)
        token_note = f"\n📊 تقدير تقريبي لحجم النص الناتج: ~{est_tokens:,} توكن (رقم تقريبي جداً، مش دقيق)"

        # جزء المدة/الحجم بالإنجليزي بالكامل زي باقي الأماكن (راجع _fmt_min_mb)
        if not ask_yesno(
            "تأكيد المعالجة",
            f"هتعمل «{action_desc}» لـ {len(clean)} جزء/أجزاء\n"
            f"Total: {_fmt_min_mb(total_minutes, total_mb)}{token_note}{warn}\n\nتكمل؟",
        ):
            return

        self._log(f"بدأ {action_desc} لـ {len(clean)} جزء/أجزاء (إجمالي {total_minutes:.1f} min)...")
        self._processing_thread = threading.Thread(
            target=self._process_worker, args=(lecture, clean, explain, mode), daemon=True
        )
        self._processing_thread.start()

    def _begin_processing(self):
        self._processing = True
        self._cancel_processing_event.clear()
        def _show_btn():
            self.btn_cancel_processing.config(
                text="🛑 إلغاء", state="normal",
                bg="#fdecea", fg=PALETTE["danger"], cursor="hand2",
            )
            # يظهر مباشرة على يمين شريط التقدم بتناسق تام
            self.btn_cancel_processing.pack(side="right", padx=(8, 0))
        self.root.after(0, _show_btn)

    def _end_processing(self):
        self._processing = False
        def _hide_btn():
            self.btn_cancel_processing.config(
                text="🛑 إلغاء", state="normal",
                bg="#fdecea", fg=PALETTE["danger"], cursor="hand2",
            )
            self.btn_cancel_processing.pack_forget()
        self.root.after(0, _hide_btn)

    def _cancel_processing(self):
        if not self._processing:
            return
        if ask_yesno("إلغاء العملية", "هل تريد إلغاء العملية الجارية الآن فوراً؟\n(سيتم حفظ الأجزاء التي اكتملت بالفعل)"):
            self._cancel_processing_event.set()
            self.btn_cancel_processing.config(
                text="⏳ جاري الإلغاء...", state="disabled",
                bg="#f5f5f5", fg=PALETTE["text_muted"], cursor="watch",
            )
            self._log("🛑 تم طلب الإلغاء الفوري - جاري إيقاف العملية وحفظ ما تم إنجازه...")

    def _maybe_suggest_nvidia_after_drop(self):
        """
        لو حصل توقف جزئي (drop) في التلخيص، وNVIDIA مش متسجل، بنقترح
        عليه يضيفه كـ fallback تالت - مرة واحدة بس لكل جلسة تشغيل، عشان
        منزعجوش بنفس الاقتراح كل مرة يحصل فيها drop.
        """
        if getattr(self, "_nvidia_suggested_this_session", False):
            return
        if process_lecture.NVIDIA_API_KEY.strip():
            return
        self._nvidia_suggested_this_session = True
        import first_run_setup
        first_run_setup.prompt_for_missing_key(
            self.root, PALETTE, "nvidia", on_done=self._on_nvidia_suggestion_done,
            context="drop_warning",
        )

    def _on_nvidia_suggestion_done(self, saved: bool):
        if saved:
            self._refresh_api_status_label()
            self._log("✓ تم حفظ مفتاح NVIDIA - هيتستخدم تلقائي كـ fallback تالت من دلوقتي.")

    def _process_worker(self, lecture: str, selected_paths: list, explain: bool, mode: str = "lecture"):
        self._begin_processing()
        try:
            state = load_state(lecture)
            full_text = process_lecture.transcribe_files(
                lecture, state, selected_paths, delete_after_success=self.delete_after_var.get(),
            )
            if not full_text:
                self._log_threadsafe("مفيش نص متفرغ.")
                return

            if explain and not self._cancel_processing_event.is_set():
                # استراحة قصيرة بين مرحلة التفريغ ومرحلة التلخيص - المرحلتين
                # بيشاركوا نفس سقف الـ rate limit عند بعض المزوّدين (زي
                # Groq)، فبنديله فرصة "يتنفس" قبل ما نبدأ نضغط عليه تاني.
                self._log_threadsafe("⏳ استراحة قصيرة قبل مرحلة التلخيص...")
                try:
                    process_lecture._cancellable_sleep(8.0)
                except Exception:
                    pass
                if self._cancel_processing_event.is_set():
                    self._log_threadsafe("🛑 تم إلغاء العملية قبل بدء مرحلة التلخيص.")
                    return
                # التلخيص بيقف عند حدود الأجزاء المحددة بس - لو فيه نص قديم
                # متراكم من قبل كده لسه مش متلخص (مثلاً من محاولة فشلت)،
                # مش هيتجاب زيادة عن التحديد الحالي من غير قصد.
                end_chars = self._end_chars_for_selection(state, selected_paths)
                completed = process_lecture.summarize_new_part(
                    lecture, full_text, state, mode=mode, end_chars=end_chars,
                )
                if completed:
                    self._log_threadsafe(f"✓ خلص! النوتس محفوظة في: {MARKDOWN_FOLDER / (lecture + '.md')}")
                else:
                    self._log_threadsafe(
                        "⚠ اتحفظ اللي خلص لحد دلوقتي بس مش كل الجزء الجديد - دوس 'فرّغ + لخص' تاني عشان تكمل الباقي."
                    )
                    self.root.after(300, self._maybe_suggest_nvidia_after_drop)
            elif not explain:
                self._log_threadsafe(f"✓ خلص التفريغ! النص الخام في: {TRANSCRIPT_FOLDER / (lecture + '.txt')}")
            self.root.after(0, _beep)

        except Exception as e:
            self._log_threadsafe(f"⚠ حصل خطأ أثناء المعالجة: {e}")
        finally:
            self._end_processing()
            self.root.after(0, self._refresh_chunks)
            self._progress_threadsafe(0, 0)

    # ---------------------------------------------------------- Notes-only (no re-transcribe)
    def _start_notes_only(self, mode: str = "lecture"):
        self._refresh_remote_config_async()  # نفس فكرة _start_processing فوق
        lecture = self.current_lecture
        if not lecture:
            show_warning("تنبيه", "اختار محاضرة/جلسة الأول.")
            return
        if self._processing or (self._processing_thread is not None and self._processing_thread.is_alive()):
            show_warning("تنبيه", "فيه عملية تفريغ/تلخيص شغالة أو جاري إلغاؤها بالفعل - استنى تخلص الأول.")
            return

        transcript_path = TRANSCRIPT_FOLDER / f"{lecture}.txt"
        if not transcript_path.exists():
            show_info("تنبيه", "مفيش نص متفرغ لسه لهذه المحاضرة (فرّغ الأول).")
            return

        # نلقط الأجزاء المحددة دلوقتي في الليست - هتستخدم بعد كده تحدّد
        # التلخيص يوقف عند حدودها بس، بدل ما ياخد كل النص الجديد المتراكم
        # (اللي ممكن يكون فيه نص أقدم لسه مش متلخص من محاولة سابقة فشلت).
        selected_paths = self._get_selected_paths()

        self._log("بدأ تحويل النص المفرّغ الموجود لنوتس (من غير تفريغ صوت إضافي)...")
        self._processing_thread = threading.Thread(
            target=self._notes_only_worker, args=(lecture, transcript_path, mode, selected_paths), daemon=True
        )
        self._processing_thread.start()

    def _notes_only_worker(self, lecture: str, transcript_path, mode: str = "lecture", selected_paths: list = None):
        self._begin_processing()
        try:
            state = load_state(lecture)
            with open(transcript_path, "r", encoding="utf-8") as f:
                full_text = f.read()

            if not full_text.strip():
                self._log_threadsafe("النص الخام فاضي.")
                return

            end_chars = self._end_chars_for_selection(state, selected_paths or [])
            if end_chars is not None:
                self._log_threadsafe(
                    f"[i] هيلخّص لحد نهاية الأجزاء المحددة بس ({len(selected_paths)} جزء/أجزاء)، مش كل النص الجديد المتراكم."
                )
            completed = process_lecture.summarize_new_part(
                lecture, full_text, state, mode=mode, end_chars=end_chars,
            )
            if completed:
                self._log_threadsafe(f"✓ خلص! النوتس محفوظة في: {MARKDOWN_FOLDER / (lecture + '.md')}")
            else:
                self._log_threadsafe(
                    "⚠ اتحفظ اللي خلص لحد دلوقتي بس مش كل الجزء الجديد - دوس الزرار تاني عشان تكمل الباقي."
                )
                self.root.after(300, self._maybe_suggest_nvidia_after_drop)
            self.root.after(0, _beep)

        except Exception as e:
            self._log_threadsafe(f"⚠ حصل خطأ أثناء تحويل النوتس: {e}")
        finally:
            self._end_processing()
            self.root.after(0, self._refresh_chunks)
            self._progress_threadsafe(0, 0)

    # ---------------------------------------------------------- Undo
    def _undo_last_update(self):
        lecture = self.current_lecture
        if not lecture:
            show_warning("تنبيه", "اختار محاضرة/جلسة الأول.")
            return

        if not ask_yesno(
            "تراجع عن آخر تحديث",
            "هيتشال آخر قسم نوتس اتضاف لملف الملخص، وترجع الأجزاء المرتبطة "
            "بيه لحالة \"متفرّغ\" (تقدر تحوّلها لنوتس تاني بعدين).\n\nمتأكد؟",
        ):
            return

        try:
            success = process_lecture.undo_last_notes_update(lecture)
            if success:
                remaining = len(load_state(lecture).get("_undo_stack", []))
                extra = f" (متبقي {remaining} خطوة/خطوات تراجع)" if remaining else " (مفيش خطوات تراجع تانية متاحة)"
                self._log(f"↩ اتلغى آخر تحديث نوتس للمحاضرة: {lecture}{extra}")
            else:
                self._log("مفيش تحديث سابق يتلغى لهذه المحاضرة.")
        except Exception as e:
            self._log(f"⚠ حصل خطأ أثناء التراجع: {e}")
        finally:
            self._refresh_chunks()

    # ---------------------------------------------------------- Selective delete
    def _open_delete_dialog(self):
        lecture = self.current_lecture
        if not lecture:
            show_warning("تنبيه", "اختار محاضرة/جلسة الأول.")
            return
        if self.recording:
            show_warning("تنبيه", "وقّف التسجيل الأول قبل ما تمسح بيانات المحاضرة.")
            return

        state = load_state(lecture)
        chunks = list_lecture_chunks(lecture, state)

        win = tk.Toplevel(self.root)
        win.title("مسح بيانات المحاضرة")
        win.configure(bg=PALETTE["bg"])
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()
        win.geometry("780x620")

        header = tk.Frame(win, bg=PALETTE["danger"], width=780)
        header.pack(fill="x")
        header.pack_propagate(False)
        header.configure(height=64)
        tk.Label(
            header, text="🗑  مسح بيانات المحاضرة", bg=PALETTE["danger"], fg="white",
            font=("Segoe UI", 14, "bold"), anchor="w",
        ).pack(side="left", padx=20, pady=14)

        ttk.Label(
            win, text=f"اختار بالظبط أي ريكورد وأي تفريغ عايز تمسحه من «{_isolate_ltr_runs_label(lecture)}»:",
            background=PALETTE["bg"], foreground=PALETTE["text"],
            font=("Segoe UI", 10, "bold"), justify="right", wraplength=720,
        ).pack(anchor="e", padx=16, pady=(16, 4))

        ttk.Label(
            win,
            # سطرين صريحين (\n) بدل الاعتماد على wraplength التلقائي -
            # حساب عرض الخط بيختلف بين ويندوز ولينكس خصوصًا مع الإيموجي،
            # فسطر صريح مضمون 100% على أي نظام تشغيل.
            text="🎙 = ملف الصوت الخام لهذا الجزء\n"
                 "📝 = التفريغ بتاعه بس (متاح للأجزاء المتفرّغة اللي لسه "
                 "مش متشرّحة فقط، لأن اللي اتشرح بالفعل بُنيت النوتس عليه)",
            background=PALETTE["bg"], foreground=PALETTE["text_muted"],
            font=("Segoe UI", 8), justify="right", wraplength=720,
        ).pack(anchor="e", padx=16, pady=(0, 8))

        # ---------------------------------------------------------------
        # جدول بأعمدة عرضها بكسل ثابت (مش width بالحروف زي قبل) - عشان
        # الهيدر والصفوف يتطابقوا بالظبط. width بالحروف بيختلف قياسه حسب
        # نوع الخط/محتوى كل خلية، فمكنش فيه ضمان تطابق فعلي - أما Frame
        # بعرض بكسل محدد مع pack_propagate(False) فبياخد نفس المساحة
        # بالظبط في كل مكان يتستخدم فيه، فالأعمدة بتتصاف صح مضمون.
        # ---------------------------------------------------------------
        COL_WIDTHS = {"tr_cb": 34, "audio_cb": 34, "status": 130, "duration": 150, "filename": 300}

        def _make_cell(parent, width, bg):
            cell = tk.Frame(parent, width=width, height=30, bg=bg)
            cell.pack_propagate(False)
            return cell

        list_outer = ttk.Frame(win, style="Card.TFrame")
        list_outer.pack(fill="both", expand=True, padx=16)

        header = tk.Frame(list_outer, bg=PALETTE["card"])
        header.pack(fill="x", pady=(0, 2))
        # الهيدر بيتحط جوه wrapper بعرض ثابت (= مجموع عرض الأعمدة بالظبط)
        # ومربوط بـ side="left" - يعني بداياه دايمًا من x=0 في list_outer.
        # الصفوف تحت (inner جوه الـ canvas) برضه متحطة بـ anchor="nw" يعني
        # بداياها من x=0 في الـ canvas، والـ canvas نفسه بياخد نفس عرض
        # list_outer بالظبط (fill="both", expand=True). فبكده الاتنين
        # (الهيدر وصفوف البيانات) بيبدأوا من نفس نقطة x=0 تمامًا، فالأعمدة
        # بتتصاف فوق بعض صح - بدل الشكل القديم اللي كان بيخلي الهيدر يلزق
        # بحافة يمين list_outer الواسعة (fill="x") بينما الصفوف بتتصاف
        # لحافة يمين الـ inner الأضيق (بعرض مجموع الأعمدة بس)، فبيحصل فرق
        # (drift) بينهم بمقدار الفراغ الغير مستخدم على يسار الـ inner.
        TOTAL_COL_WIDTH = sum(COL_WIDTHS.values())
        header_row = tk.Frame(header, width=TOTAL_COL_WIDTH, height=30, bg=PALETTE["card"])
        header_row.pack_propagate(False)
        header_row.pack(side="left")
        # ترتيب الأعمدة من اليمين لليسار (RTL): اسم الملف، المدة، الحالة،
        # شيك الصوت، شيك التفريغ - بنعبّي من side="right" بنفس الترتيب.
        for key, text in [
            ("filename", "اسم الملف"), ("duration", "المدة/الحجم"),
            ("status", "الحالة"), ("audio_cb", "🎙"), ("tr_cb", "📝"),
        ]:
            cell = _make_cell(header_row, COL_WIDTHS[key], PALETTE["card"])
            cell.pack(side="right")
            # أيقونات الهيدر (🎙/📝) بخط أكبر عشان تبان واضحة، مش نفس حجم
            # نص العناوين التانية اللي أصغر بطبيعتها
            is_icon = key in ("audio_cb", "tr_cb")
            tk.Label(
                cell, text=text, bg=PALETTE["card"], fg=PALETTE["text_muted"],
                font=("Segoe UI", 13 if is_icon else 8, "normal" if is_icon else "bold"),
            ).pack(expand=True)
        ttk.Separator(list_outer, orient="horizontal").pack(fill="x", pady=(0, 4))

        list_container = ttk.Frame(list_outer, style="Card.TFrame")
        list_container.pack(fill="both", expand=True)

        canvas = tk.Canvas(list_container, highlightthickness=0, bg=PALETTE["card"], height=280)
        vsb = ttk.Scrollbar(list_container, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas, style="Card.TFrame")
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=vsb.set)
        canvas.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        audio_vars: dict[str, tk.BooleanVar] = {}
        transcript_vars: dict[str, tk.BooleanVar] = {}

        if not chunks:
            ttk.Label(
                inner, text="مفيش أجزاء صوت مسجلة لهذه المحاضرة.",
                background=PALETTE["card"], foreground=PALETTE["text_muted"],
            ).pack(anchor="e", padx=4, pady=10)

        for row_i, c in enumerate(chunks):
            status_color = STATUS_COLORS.get(c["status"], PALETTE["text_muted"])
            status_text = STATUS_LABELS.get(c["status"], c["status"])
            duration_text = _fmt_min_mb(c["duration_sec"] / 60, c["size_mb"])

            row_bg = PALETTE["card"] if row_i % 2 == 0 else PALETTE["bg"]
            row = tk.Frame(inner, bg=row_bg)
            row.pack(fill="x")

            cell_fn = _make_cell(row, COL_WIDTHS["filename"], row_bg)
            cell_fn.pack(side="right")
            tk.Label(
                cell_fn, text=c["filename"], bg=row_bg, fg=PALETTE["text"],
                font=("Segoe UI", 9), anchor="e", justify="right",
            ).pack(fill="both", expand=True, padx=4)

            cell_dur = _make_cell(row, COL_WIDTHS["duration"], row_bg)
            cell_dur.pack(side="right")
            tk.Label(
                cell_dur, text=duration_text, bg=row_bg, fg=PALETTE["text_muted"],
                font=("Segoe UI", 9),
            ).pack(expand=True)

            cell_status = _make_cell(row, COL_WIDTHS["status"], row_bg)
            cell_status.pack(side="right")
            tk.Label(
                cell_status, text=status_text, bg=row_bg, fg=status_color,
                font=("Segoe UI", 9, "bold"),
            ).pack(expand=True)

            v_audio = tk.BooleanVar(value=False)
            audio_vars[c["filename"]] = v_audio
            cell_audio_cb = _make_cell(row, COL_WIDTHS["audio_cb"], row_bg)
            cell_audio_cb.pack(side="right")
            tk.Checkbutton(
                cell_audio_cb, variable=v_audio, bg=row_bg, activebackground=row_bg,
                highlightthickness=0, bd=0,
            ).pack(expand=True)

            cell_tr_cb = _make_cell(row, COL_WIDTHS["tr_cb"], row_bg)
            cell_tr_cb.pack(side="right")
            if c["status"] == "transcribed":
                v_tr = tk.BooleanVar(value=False)
                transcript_vars[c["filename"]] = v_tr
                tk.Checkbutton(
                    cell_tr_cb, variable=v_tr, bg=row_bg, activebackground=row_bg,
                    highlightthickness=0, bd=0,
                ).pack(expand=True)
            else:
                # فراغ بنفس عرض عمود الشيك بوكس عشان العمود يفضل متصاف
                # حتى للصفوف اللي مالهاش خيار تفريغ (متسجل بس أو متشرّح بالفعل)
                tk.Label(cell_tr_cb, text="—", bg=row_bg, fg=PALETTE["border"]).pack(expand=True)

        sep = ttk.Separator(win, orient="horizontal")
        sep.pack(fill="x", padx=16, pady=(12, 8))

        # لو مفيش ملف نوتس أصلاً للمحاضرة دي، الـ checkbox بيتعطّل (مش
        # بس يتسيب قابل للتحديد) - قبل كده كان ممكن تحدده وتدوس "امسح
        # المحدد"، فيظهر في رسالة التأكيد واللوج "هتمسح: كل النوتس" رغم
        # إن مفيش ملف من الأساس يتمسح - انطباع غلط إن حاجة اتمسحت فعلاً.
        notes_exist = (MARKDOWN_FOLDER / f"{lecture}.md").exists()
        var_notes = tk.BooleanVar(value=False)
        notes_cb = ttk.Checkbutton(
            win,
            text=("🧠 امسح كل الملخص/النوتس (Markdown) للمحاضرة دي" if notes_exist
                  else "🧠 مفيش ملف نوتس لهذه المحاضرة أصلاً"),
            variable=var_notes,
        )
        if not notes_exist:
            notes_cb.state(["disabled"])
        notes_cb.pack(anchor="e", padx=16, pady=3)

        ttk.Label(
            win, text="⚠ المسح نهائي ومش هترجع فيه.",
            background=PALETTE["bg"], foreground=PALETTE["danger"],
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor="e", padx=16, pady=(10, 10))

        row_btns = ttk.Frame(win, style="Card.TFrame")
        row_btns.pack(fill="x", padx=16, pady=(0, 16))

        def _do_delete():
            chosen_audio = [fn for fn, v in audio_vars.items() if v.get()]
            chosen_transcript = [fn for fn, v in transcript_vars.items() if v.get()]
            del_notes = var_notes.get()

            if not chosen_audio and not chosen_transcript and not del_notes:
                show_info("تنبيه", "اختار حاجة واحدة على الأقل عشان تتمسح.")
                return

            parts_desc = []
            if chosen_audio:
                parts_desc.append(f"{len(chosen_audio)} ملف صوت")
            if chosen_transcript:
                parts_desc.append(f"تفريغ {len(chosen_transcript)} جزء")
            if del_notes:
                parts_desc.append("كل النوتس")

            if not self._confirm_destructive_by_typing(
                lecture,
                f"هتمسح نهائياً: {'، '.join(parts_desc)}.\nالمسح نهائي ومفيش نسخة احتياطية.",
                parent_win=win,
            ):
                return

            win.destroy()
            self._log(f"بدأ مسح ({'، '.join(parts_desc)}) للمحاضرة: {lecture}")
            threading.Thread(
                target=self._delete_worker,
                args=(lecture, chosen_audio, chosen_transcript, del_notes),
                daemon=True,
            ).start()

        btn_confirm = self._card_button(
            row_btns, "🗑 امسح المحدد", _do_delete, PALETTE["danger"], PALETTE["danger_dark"],
        )
        btn_confirm.pack(side="right")

        btn_cancel = self._outline_button(
            row_btns, "إلغاء", win.destroy, PALETTE["text_muted"],
        )
        btn_cancel.pack(side="right", padx=(0, 8))

        # -----------------------------------------------------------
        # منطقة خطر منفصلة بصريًا تمامًا عن باقي الشاشة (حدود + خلفية
        # مميزة ولون زرار أغمق من "danger" العادي) - "امسح المحدد" فوق
        # بيمسح بس اللي حددته ولسه المحاضرة نفسها موجودة في القايمة،
        # أما الزرار ده فبيمسح المحاضرة بالكامل (صوت + تفريغ + نوتس +
        # سجلها نفسه) ومش هتلاقيها في القايمة تاني خالص - ده أخطر إجراء
        # في الشاشة فمينفعش يبان بنفس وزن باقي الأزرار.
        danger_zone = tk.Frame(
            win, bg="#fdeceb", highlightbackground=PALETTE["danger_critical"],
            highlightthickness=2, bd=0,
        )
        danger_zone.pack(fill="x", padx=16, pady=(4, 16))

        tk.Label(
            danger_zone,
            text="🔥 منطقة الخطر",
            bg="#fdeceb", fg=PALETTE["danger_critical"],
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="e", padx=14, pady=(10, 2))

        tk.Label(
            danger_zone,
            text=f"مسح «{_isolate_ltr_runs_label(lecture)}» بالكامل نهائيًا - كل ملفات الصوت والتفريغ والنوتس،\n"
                 "وسجل المحاضرة نفسه (هتختفي تمامًا من قائمة المحاضرات، مش هتفضل فاضية).",
            bg="#fdeceb", fg=PALETTE["text"], font=("Segoe UI", 9),
            justify="right",
        ).pack(anchor="e", padx=14, pady=(0, 10))

        def _do_delete_entire_lecture():
            if not self._confirm_destructive_by_typing(
                lecture,
                f"هتمسح «{lecture}» بالكامل نهائيًا: كل الصوت والتفريغ والنوتس وسجل "
                "المحاضرة نفسه.\nمش هتلاقيها في القائمة تاني، والمسح نهائي ومفيش نسخة احتياطية.",
                parent_win=win,
            ):
                return
            win.destroy()
            self._log(f"بدأ مسح المحاضرة بالكامل: {lecture}")
            threading.Thread(
                target=self._delete_lecture_completely_worker,
                args=(lecture,), daemon=True,
            ).start()

        btn_delete_all = self._card_button(
            danger_zone, "🔥 امسح المحاضرة بالكامل نهائيًا", _do_delete_entire_lecture,
            PALETTE["danger_critical"], PALETTE["danger_critical_dark"],
        )
        btn_delete_all.pack(anchor="e", padx=14, pady=(0, 12))

        # الطول الثابت "780x620" فوق كان كافي قبل إضافة "منطقة الخطر" -
        # دلوقتي بعد ما المحتوى كله اتبنى، بنعيد حساب الطول الفعلي
        # المطلوب (العرض فاضل ثابت 780) بدل ما نخمّن رقم ثابت جديد
        # ممكن يتقطع على خط/دقة شاشة مختلفة (نفس باج تصغير الأزرار اللي
        # اتصلح قبل كده في شاشة "محاضرة جديدة").
        win.update_idletasks()
        h = min(win.winfo_reqheight() + 4, win.winfo_screenheight() - 80)
        x = self.root.winfo_x() + (self.root.winfo_width() - 780) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - h) // 2
        screen_w, screen_h = win.winfo_screenwidth(), win.winfo_screenheight()
        x = max(0, min(x, screen_w - 780))
        y = max(0, min(y, screen_h - h))
        win.geometry(f"780x{h}+{x}+{y}")

    def _confirm_destructive_by_typing(self, lecture: str, message: str, parent_win=None) -> bool:
        """تأكيد إضافي للعمليات اللي مالهاش رجعة: بدل Yes/No بس (سهل جداً
        تدوسه بسرعة من غير ما تخد بالك)، لازم تكتب اسم المحاضرة بالظبط
        عشان تأكد إنك واخد بالك فعلاً إيه اللي هيتمسح نهائي. زرار "نسخ
        الاسم" موجود عشان اليوزر يلصقه علطول (Ctrl+V) بدل ما يكتبه يدوي
        ويغلط في حرف - المطابقة نص بنص فحرف زيادة/ناقص كفاية إنها ترفض.

        parent_win: النافذة اللي اتفتح منها التأكيد ده (مثلاً شاشة "مسح
        بيانات المحاضرة") - بنتمركز فوقها هي بالذات، مش فوق النافذة
        الرئيسية بس، وإلا لو parent_win مكانها مختلف عن self.root (أو
        متحركة) كان التأكيد بيطلع في مكان عشوائي من غير أي ارتباط بصري
        بالنافذة اللي فتحته."""
        parent_win = parent_win or self.root

        win = tk.Toplevel(self.root)
        win.title("تأكيد نهائي")
        win.configure(bg=PALETTE["bg"])
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        WIN_W, WIN_H = 440, 300
        x = parent_win.winfo_x() + (parent_win.winfo_width() - WIN_W) // 2
        y = parent_win.winfo_y() + (parent_win.winfo_height() - WIN_H) // 2
        screen_w, screen_h = win.winfo_screenwidth(), win.winfo_screenheight()
        x = max(0, min(x, screen_w - WIN_W))
        y = max(0, min(y, screen_h - WIN_H))
        win.geometry(f"{WIN_W}x{WIN_H}+{x}+{y}")

        header = tk.Frame(win, bg=PALETTE["danger"], width=440)
        header.pack(fill="x")
        header.pack_propagate(False)
        header.configure(height=56)
        tk.Label(
            header, text="⚠  تأكيد نهائي", bg=PALETTE["danger"], fg="white",
            font=("Segoe UI", 13, "bold"), anchor="w",
        ).pack(side="left", padx=20, pady=12)

        ttk.Label(
            win, text=_isolate_ltr_runs_label(message), background=PALETTE["bg"], foreground=PALETTE["danger"],
            font=("Segoe UI", 10, "bold"), justify="right", wraplength=400,
        ).pack(anchor="e", padx=16, pady=(16, 10))

        ttk.Label(
            win, text="اكتب اسم المحاضرة بالظبط عشان تأكد:",
            background=PALETTE["bg"], foreground=PALETTE["text"],
            justify="right", wraplength=400,
        ).pack(anchor="e", padx=16)

        row_name = ttk.Frame(win, style="Card.TFrame")
        row_name.pack(fill="x", padx=16, pady=(4, 12))

        def _copy_lecture_name():
            self.root.clipboard_clear()
            self.root.clipboard_append(lecture)
            self.root.update()

        btn_copy_name = self._outline_button(
            row_name, "📋 نسخ الاسم", _copy_lecture_name, PALETTE["text_muted"],
            padx=8, pady=4,
        )
        btn_copy_name.pack(side="left")
        _add_tooltip(btn_copy_name, "نسخ اسم المحاضرة بالظبط للـ clipboard عشان تلصقه (Ctrl+V) في الخانة تحت")

        # النص المعروض بس (_isolate_ltr_runs) - متغيّر lecture الأصلي
        # يفضل زي ما هو من غير لمس، لأنه مستخدم في المقارنة (_confirm)
        # والنسخ للـ clipboard (_copy_lecture_name)، وعلامات العزل
        # الخفية (LRI/PDI) هتبوّظ المطابقة لو اتحطت جوه القيمة الأصلية.
        name_label = ttk.Label(
            row_name, text=f"«{_isolate_ltr_runs_label(lecture)}»", background=PALETTE["bg"],
            foreground=PALETTE["accent_dark"], font=("Segoe UI", 9, "bold"),
            justify="right",
        )
        name_label.pack(side="right", fill="x", expand=True, padx=(0, 8))

        entry_var = tk.StringVar()
        entry = ttk.Entry(win, textvariable=entry_var, justify="right")
        entry.pack(fill="x", padx=16, pady=(0, 16))
        entry.focus_set()

        result = {"ok": False}

        def _confirm():
            if entry_var.get().strip() == lecture:
                result["ok"] = True
                win.destroy()
            else:
                show_warning("تنبيه", "الاسم مش مطابق - المسح اتلغى.")

        row = ttk.Frame(win, style="Card.TFrame")
        row.pack(fill="x", padx=16, pady=(0, 16))
        self._card_button(row, "🗑 تأكيد المسح", _confirm, PALETTE["danger"], PALETTE["danger_dark"]).pack(
            side="right"
        )
        self._outline_button(row, "إلغاء", win.destroy, PALETTE["text_muted"]).pack(
            side="right", padx=(0, 8)
        )

        entry.bind("<Return>", lambda e: _confirm())
        self.root.wait_window(win)
        return result["ok"]

    def _delete_worker(self, lecture: str, audio_files: list, transcript_files: list, del_notes: bool):
        try:
            parts = []

            if audio_files or transcript_files:
                report = delete_specific_files(
                    lecture, audio_filenames=audio_files, transcript_filenames=transcript_files,
                )
                if report["audio_deleted"]:
                    parts.append(f"{len(report['audio_deleted'])} ملف صوت")
                if report["transcript_deleted"]:
                    parts.append(f"تفريغ {len(report['transcript_deleted'])} جزء")
                if report["transcript_skipped_explained"]:
                    self._log_threadsafe(
                        "⚠ اتجاهل تفريغ الأجزاء دي لأنها اتشرحت بالفعل: "
                        + "، ".join(report["transcript_skipped_explained"])
                    )

            if del_notes:
                notes_report = delete_lecture_data(lecture, delete_notes=True)
                if notes_report["notes"]:
                    parts.append("ملف النوتس")

            if parts:
                self._log_threadsafe(f"✓ اتمسح: {'، '.join(parts)}")
            else:
                self._log_threadsafe("مفيش ملفات كانت موجودة أصلاً عشان تتمسح.")
        except Exception as e:
            self._log_threadsafe(f"⚠ حصل خطأ أثناء المسح: {e}")
        finally:
            self.root.after(0, self._refresh_chunks)

    def _delete_lecture_completely_worker(self, lecture: str):
        try:
            report = delete_lecture_completely(lecture)
            parts = []
            if report["audio_files"]:
                parts.append(f"{report['audio_files']} ملف صوت")
            if report["transcript"]:
                parts.append("التفريغ")
            if report["notes"]:
                parts.append("النوتس")
            if report["state"]:
                parts.append("سجل المحاضرة نفسه")
            if parts:
                self._log_threadsafe(f"✓ اتمسحت «{lecture}» بالكامل: {'، '.join(parts)}")
            else:
                self._log_threadsafe(f"مفيش ملفات كانت موجودة أصلاً لـ «{lecture}».")
        except Exception as e:
            self._log_threadsafe(f"⚠ حصل خطأ أثناء مسح المحاضرة بالكامل: {e}")
        finally:
            # المحاضرة المتمسوحة ممكن تكون لسه هي المحددة في القايمة -
            # لازم نصفّر lecture_var الأول وإلا _refresh_lecture_list
            # هيحافظ على اسمها القديم (اللي بقى مش موجود في القائمة)
            # بدل ما يختار أول محاضرة متاحة بعدها.
            def _after():
                if self._clean_lecture_name(self.lecture_var.get()) == lecture:
                    self.lecture_var.set("")
                self._refresh_lecture_list()
            self.root.after(0, _after)

    # ---------------------------------------------------------- Notes viewer
    def _open_markdown_file(self):
        lecture = self.current_lecture
        md_path = MARKDOWN_FOLDER / f"{lecture}.md"
        if not md_path.exists():
            show_info("تنبيه", "مفيش ملف نوتس لسه لهذه المحاضرة.")
            return
        try:
            os.startfile(str(md_path))
        except Exception as e:
            show_error("خطأ", f"مقدرش أفتح الملف: {e}")

    def _show_transcript_viewer(self):
        lecture = self.current_lecture
        txt_path = TRANSCRIPT_FOLDER / f"{lecture}.txt" if lecture else None
        if not lecture or not txt_path.exists():
            show_info("تنبيه", "مفيش ملف تفريغ لسه لهذه المحاضرة.")
            return

        with open(txt_path, "r", encoding="utf-8") as f:
            content = f.read()

        win = tk.Toplevel(self.root)
        win.title(f"تفريغ: {_isolate_ltr_runs_label(lecture)}")
        win.geometry("820x680")
        win.configure(bg=PALETTE["bg"])

        header = tk.Frame(win, bg=PALETTE["accent"], width=820)
        header.pack(fill="x")
        header.pack_propagate(False)
        header.configure(height=52)
        tk.Label(
            header, text=f"📃  تفريغ: {_isolate_ltr_runs_label(lecture)}", bg=PALETTE["accent"], fg="white",
            font=("Segoe UI", 12, "bold"), anchor="w",
        ).pack(side="left", padx=20, pady=10)

        toolbar = ttk.Frame(win, style="TFrame")
        toolbar.pack(fill="x", padx=8, pady=(6, 0))

        copy_btn = self._card_button(
            toolbar, "📋  Copy", None, PALETTE["accent_soft"], PALETTE["accent_soft_dark"],
            font=("Segoe UI", 9, "bold"), padx=12, pady=6,
        )
        copy_btn.pack(side="left")

        def _do_copy():
            self.root.clipboard_clear()
            self.root.clipboard_append(content)
            self.root.update()
            # فيدباك بصري فوري: يتحول أخضر ومكتوب "Copied" لمدة ثانيتين،
            # بعدها يرجع لشكله وألوانه الأصلية تلقائي.
            copy_btn.config(
                text="✓  Copied", bg=PALETTE["success"], activebackground=PALETTE["success"],
            )
            copy_btn._normal_bg = PALETTE["success"]

            def _reset():
                copy_btn.config(
                    text="📋  Copy", bg=PALETTE["accent_soft"],
                    activebackground=PALETTE["accent_soft_dark"],
                )
                copy_btn._normal_bg = PALETTE["accent_soft"]

            win.after(2000, _reset)

        copy_btn.config(command=_do_copy)
        _add_tooltip(copy_btn, "Copy the entire raw transcript text to the clipboard.")

        text_frame = tk.Frame(win, bg=PALETTE["bg"])
        text_frame.pack(fill="both", expand=True, padx=8, pady=8)

        text_widget = scrolledtext.ScrolledText(
            text_frame, wrap="word", font=("Segoe UI", 11),
            bg="white", fg=PALETTE["text"], relief="flat", bd=1,
            padx=12, pady=10,
        )
        text_widget.pack(fill="both", expand=True)
        text_widget.insert("1.0", content)
        text_widget.config(state="disabled")  # عرض للقراءة بس، من غير تعديل بالغلط

    def _show_notes_viewer(self):
        lecture = self.current_lecture
        md_path = MARKDOWN_FOLDER / f"{lecture}.md" if lecture else None
        if not lecture or not md_path.exists():
            show_info("تنبيه", "مفيش ملف نوتس لسه لهذه المحاضرة.")
            return

        win = tk.Toplevel(self.root)
        win.title(f"نوتس: {_isolate_ltr_runs_label(lecture)}")
        win.geometry("820x680")
        win.configure(bg=PALETTE["bg"])

        header = tk.Frame(win, bg=PALETTE["accent"], width=820)
        header.pack(fill="x")
        header.pack_propagate(False)
        header.configure(height=52)
        tk.Label(
            header, text=f"📄  نوتس: {_isolate_ltr_runs_label(lecture)}", bg=PALETTE["accent"], fg="white",
            font=("Segoe UI", 12, "bold"), anchor="w",
        ).pack(side="left", padx=20, pady=10)

        toolbar = ttk.Frame(win, style="TFrame")
        toolbar.pack(fill="x", padx=8, pady=(6, 0))

        html_frame = HtmlFrame(win, messages_enabled=False)

        def _reload():
            self._render_notes_into(html_frame, lecture)

        btn_refresh = self._outline_button(toolbar, "🔄 تحديث", _reload, PALETTE["accent"])
        btn_refresh.pack(side="left")
        _add_tooltip(btn_refresh, "إعادة تحميل النوتس (لو اتحدثت وانت فاتح النافذة دي)")

        btn_pdf_v = self._outline_button(
            toolbar, "📑 PDF", lambda: self._export_notes_pdf(win), PALETTE["info"]
        )
        btn_pdf_v.pack(side="left", padx=(6, 0))
        _add_tooltip(btn_pdf_v, "حفظ النوتس كملف PDF")

        search_var = tk.StringVar()
        search_entry = ttk.Entry(toolbar, textvariable=search_var, width=24, justify="right")

        def _do_search(_event=None):
            term = search_var.get().strip()
            if not term:
                return
            finder = getattr(html_frame, "find_text", None)
            if finder is None:
                show_info("تنبيه", "البحث داخل النوتس مش مدعوم في نسخة tkinterweb الحالية.")
                return
            try:
                found = finder(term)
                if not found:
                    show_info("بحث", f"مفيش نتيجة لـ «{term}».")
            except Exception:
                show_info("تنبيه", "البحث داخل النوتس مش مدعوم في نسخة tkinterweb الحالية.")

        search_entry.bind("<Return>", _do_search)
        search_entry.pack(side="right", padx=(0, 4))
        self._outline_button(toolbar, "🔍 بحث", _do_search, PALETTE["text_muted"]).pack(
            side="right", padx=(0, 4)
        )
        # Ctrl+F يودّي الفوكس لحقل البحث بدل ما يتعمله بايند تاني على مستوى النافذة
        win.bind("<Control-f>", lambda e: search_entry.focus_set())
        win.bind("<Control-F>", lambda e: search_entry.focus_set())

        html_frame.pack(fill="both", expand=True)
        self._render_notes_into(html_frame, lecture)

    def _build_notes_html(self, lecture: str, for_pdf: bool = False):
        """يقرأ ملف النوتس من الديسك ويرجّع صفحة HTML كاملة (أو None لو الملف
        مش موجود). for_pdf=True بيضيف تظبيطات الطباعة (ألوان الخلفية، تقطيع
        الصفحات، الكود يلف بدل ما يتقطع)."""
        md_path = MARKDOWN_FOLDER / f"{lecture}.md"
        if not md_path.exists():
            show_info("تنبيه", "مفيش ملف نوتس لسه لهذه المحاضرة.")
            return None
        with open(md_path, "r", encoding="utf-8") as f:
            content = f.read()

        content_with_math = render_math_to_html_images(content, fg_color="#1c1c1c")
        body = md_lib.markdown(
            content_with_math,
            extensions=["fenced_code", "codehilite", "tables", "nl2br"],
            extension_configs={
                "codehilite": {"guess_lang": False, "css_class": "codehilite", "noclasses": False},
            },
        )
        body = _colorize_blockquotes(body)

        highlight_css = "\n".join(
            f'blockquote.{cls} {{ background: {bg}; border-right: 4px solid {border}; }}'
            for cls, bg, border in HIGHLIGHT_STYLES.values()
        )

        # تلوين الكود (syntax highlighting) حقيقي عن طريق Pygments بستايل
        # غامق قريب من VS Code Dark، بدل الخلفية الرمادية البسيطة القديمة.
        pygments_css = HtmlFormatter(style="monokai").get_style_defs(".codehilite")

        extra_css = ""
        if for_pdf:
            # المتصفح بيشيل ألوان الخلفية وقت الطباعة افتراضيًا - من غير السطر
            # ده صناديق الكود الغامقة بتطلع بيضا والكلام اللي فيها مبيبانش.
            extra_css = """
@page { size: A4; margin: 14mm; }
* { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { padding: 0; font-size: 13.5px; }
img { max-width: 100%; }
div.codehilite pre { white-space: pre-wrap; word-wrap: break-word; overflow: visible; }
blockquote, table, tr, div.codehilite, img { break-inside: avoid; page-break-inside: avoid; }
h1, h2, h3 { break-after: avoid; page-break-after: avoid; }
"""

        html = f"""<html dir="rtl" lang="ar">
<head><meta charset="utf-8">
<style>
body {{ direction: rtl; text-align: right; font-family: 'Segoe UI', Tahoma, sans-serif;
    padding: 20px; line-height: 1.9; font-size: 15px; }}
h1, h2, h3 {{ direction: rtl; text-align: right; border-bottom: 1px solid #ddd; padding-bottom: 6px; }}
p {{ direction: rtl; text-align: right; }}
strong, b {{ unicode-bidi: embed; }}
ul, ol {{ direction: rtl; text-align: right; padding-right: 22px; padding-left: 0;
    margin-right: 0; list-style-position: outside; }}
li {{ direction: rtl; text-align: right; margin-bottom: 6px; }}
code {{ direction: ltr; text-align: left; unicode-bidi: embed; font-family: Consolas, 'Courier New', monospace;
    background: #f4f4f4; border-radius: 4px; padding: 2px 5px; }}
div.codehilite {{ direction: ltr; text-align: left; margin: 12px 0; border-radius: 8px;
    overflow: hidden; background: #1e1e1e; box-shadow: 0 1px 4px rgba(0,0,0,0.25); }}
div.codehilite pre {{ direction: ltr; text-align: left; unicode-bidi: embed;
    font-family: Consolas, 'Courier New', monospace; font-size: 13px;
    margin: 0; padding: 14px 16px; overflow-x: auto; background: #1e1e1e; color: #d4d4d4; }}
div.codehilite code {{ background: transparent; padding: 0; }}
blockquote {{ direction: rtl; text-align: right; background: #f8f4e3; border-right: 4px solid #d4a017;
    margin: 10px 0; padding: 8px 14px; border-radius: 4px; }}
{highlight_css}
{pygments_css}
table {{ direction: rtl; border-collapse: collapse; width: 100%; margin: 12px 0; }}
td, th {{ border: 1px solid #ccc; padding: 6px 10px; text-align: right; }}
{extra_css}
</style></head>
<body>{body}</body></html>"""
        return html

    def _render_notes_into(self, html_frame, lecture: str):
        """يجهّز صفحة النوتس (Markdown + المعادلات) في ثريد خلفي وبعدين يحمّلها
        في الـ html_frame. قبل كده كان الشغل ده بيتنفذ على ثريد الواجهة نفسه،
        فالنافذة كانت بتفضل بيضا وبتهنّج لو النوتس طويلة أو فيها معادلات كتير.
        وأي خطأ بيظهر في رسالة (وفي السجل) بدل ما النافذة تفضل فاضية."""
        md_path = MARKDOWN_FOLDER / f"{lecture}.md"
        if not md_path.exists():
            show_info("تنبيه", "مفيش ملف نوتس لسه لهذه المحاضرة.")
            return
        if getattr(html_frame, "_rendering", False):
            return
        html_frame._rendering = True

        loading = tk.Label(
            html_frame.master, text="⏳ جاري تجهيز النوتس...",
            bg=PALETTE["bg"], fg=PALETTE["text_muted"], font=("Segoe UI", 11),
        )
        loading.place(relx=0.5, rely=0.5, anchor="center")

        def done(html, err):
            html_frame._rendering = False
            try:
                loading.destroy()
            except Exception:
                pass
            if err:
                self._log(f"⚠ فشل تجهيز النوتس:\n{err}")
                show_error("خطأ", f"مقدرش أجهّز النوتس:\n{err.strip().splitlines()[-1]}")
                return
            try:
                if html_frame.winfo_exists():
                    html_frame.load_html(html)
            except Exception as e:
                self._log(f"⚠ فشل عرض النوتس: {e}")
                show_error("خطأ", f"مقدرش أعرض النوتس: {e}")

        def worker():
            html, err = None, None
            try:
                html = self._build_notes_html(lecture)
            except Exception:
                err = traceback.format_exc()
            self.root.after(0, lambda: done(html, err))

        threading.Thread(target=worker, daemon=True).start()

    def _export_notes_pdf(self, parent=None):
        """يحوّل نوتس المحاضرة الحالية لملف PDF (عن طريق Edge/Chrome الموجود
        على الجهاز) ويسيب اليوزر يختار يحفظه فين."""
        if getattr(self, "_pdf_busy", False):
            show_info("تنبيه", "التحويل لـ PDF شغال دلوقتي، استنى لحد ما يخلص.")
            return
        lecture = self.current_lecture
        md_path = MARKDOWN_FOLDER / f"{lecture}.md" if lecture else None
        if not lecture or not md_path.exists():
            show_info("تنبيه", "مفيش ملف نوتس لسه لهذه المحاضرة.")
            return

        browser = pdf_export.find_browser()
        if browser is None:
            show_error(
                "خطأ",
                "التحويل لـ PDF محتاج Microsoft Edge أو Google Chrome على الجهاز، "
                "ومش لاقي أي واحد منهم.",
            )
            return

        safe_name = re.sub(r'[\\/:*?"<>|]', "_", lecture)
        pdf_path = filedialog.asksaveasfilename(
            parent=parent or self.root,
            title="احفظ النوتس كملف PDF",
            defaultextension=".pdf",
            filetypes=[("PDF", "*.pdf")],
            initialfile=f"{safe_name}.pdf",
        )
        if not pdf_path:
            return

        html = self._build_notes_html(lecture, for_pdf=True)
        if html is None:
            return

        self._pdf_busy = True
        self._log("⏳ جاري تحويل النوتس لـ PDF...")

        def worker():
            try:
                pdf_export.html_to_pdf(html, pdf_path, browser=browser)
            except Exception as e:
                self.root.after(0, lambda err=e: self._on_pdf_export_done(None, err))
            else:
                self.root.after(0, lambda: self._on_pdf_export_done(pdf_path, None))

        threading.Thread(target=worker, daemon=True).start()

    def _on_pdf_export_done(self, pdf_path, error):
        self._pdf_busy = False
        if error is not None:
            self._log(f"⚠ فشل تحويل الـ PDF: {error}")
            show_error("خطأ", f"معرفتش أحوّل النوتس لـ PDF:\n{error}")
            return
        self._log(f"✅ اتحفظ ملف الـ PDF: {pdf_path}")
        if ask_yesno("تم", "ملف الـ PDF اتعمل بنجاح. تحب تفتحه دلوقتي؟"):
            try:
                os.startfile(str(pdf_path))
            except Exception as e:
                show_error("خطأ", f"مقدرش أفتح الملف: {e}")

    # ---------------------------------------------------------- Cleanup
    def _on_close(self):
        if self.recording:
            if not ask_yesno("تنبيه", "التسجيل لسه شغال. عايز تقفل فعلاً؟"):
                return
            self.stop_flag.set()
            # مهم: كل الثريدز daemon، يعني لو قفلنا النافذة على طول من غير
            # ما نستنى، ثريد الكتابة/الضغط بيتقتل فجأة نص الشغل وممكن يبوظ
            # آخر جزء صوتي. بدل ما نقفل على طول، بنستنى الثريد يخلص فعلياً
            # (يقفل الملف ويضغطه) قبل ما نعمل destroy.
            self.record_btn.config(state="disabled")
            self.status_label.config(text="⏳ بيقفل ويحفظ آخر جزء قبل الإغلاق...", foreground=PALETTE["warning"])
            self._log("جاري حفظ آخر جزء تسجيل قبل إغلاق البرنامج، من فضلك استنى...")
            self._wait_write_thread_then_close()
            return
        elif self._processing:
            if not ask_yesno(
                "تنبيه",
                "فيه عملية تفريغ/تلخيص شغالة دلوقتي. لو قفلت البرنامج دلوقتي "
                "ممكن يضيع جزء من الشغل الحالي.\n\nعايز تقفل فعلاً؟",
            ):
                return
        self.root.destroy()

    def _wait_write_thread_then_close(self, waited_ms: int = 0):
        """بيستنى ثريد الكتابة (اللي بيقفل الملف الحالي ويضغطه) يخلص فعلياً
        قبل إغلاق النافذة، بدل قفل فوري ممكن يقطع الكتابة نص الطريق.
        فيه حد أقصى للانتظار (30 ثانية) كـ fallback احتياطي بس، عشان
        البرنامج ميفضلش عالق لو حصل عطل غريب في الثريد نفسه."""
        capture_done = self._capture_thread is None or not self._capture_thread.is_alive()
        write_done = self._write_thread is None or not self._write_thread.is_alive()
        if (capture_done and write_done) or waited_ms >= 30000:
            self.root.destroy()
            return
        self.root.after(200, self._wait_write_thread_then_close, waited_ms + 200)


def main():
    root = tk.Tk()
    app = StudyApp(root)
    root.protocol("WM_DELETE_WINDOW", app._on_close)
    root.mainloop()


if __name__ == "__main__":
    main()