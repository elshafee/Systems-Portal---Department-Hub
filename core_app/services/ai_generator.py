"""
services/ai_generator.py
Multi-provider AI text generation with automatic rate-limit failover.
Provider order: Groq → Cloudflare → Gemini → DeepSeek. Confidential text goes to the first two only.
"""

import logging
import os
import re

logger = logging.getLogger(__name__)

# ─── Recipient normalization ──────────────────────────────────────────────────
RECIPIENT_MAP = {
    "it department": "إدارة تقنية المعلومات",
    "it": "إدارة تقنية المعلومات",
    "hr": "إدارة الموارد البشرية",
    "hr department": "إدارة الموارد البشرية",
    "finance department": "الإدارة المالية",
    "finance": "الإدارة المالية",
    "president": "السيد الأستاذ الدكتور/ رئيس الجامعة",
    "dean": "السيد الأستاذ الدكتور/ عميد الكلية",
    "vice dean": "السيد الأستاذ الدكتور/ وكيل الكلية",
}


def normalize_recipient(recipient: str) -> str:
    key = recipient.strip().lower()
    if key in RECIPIENT_MAP:
        return RECIPIENT_MAP[key]
    return recipient


# ─── System prompts ────────────────────────────────────────────────────────────
EXTRACTION_SYSTEM = """أنت مساعد ذكي متخصص في تحليل المراسلات الرسمية والخطابات الإدارية باللغة العربية.
مهمتك: قراءة النص المستخرج من المستند المرفق واستخراج الحقول التالية منه بدقة تامة:

1. recipient (المرسل إليه / الجهة أو القسم):
   - مثال: "مكتب السيد الأستاذ الدكتور / رئيس الجامعة" أو "كلية الهندسة".
   - استخرج اسم الجهة كاملاً كما هو مكتوب في الخطاب (مثلاً إذا كان مكتوباً "مكتب نائب رئيس الجامعة" اكتبها كاملة).
   - إذا كان الخطاب موجهاً لشخص بصفته، يمكن أن يكون الـ recipient هو الإدارة أو المكتب التابع له.

2. holder_name (اسم الشخص الموجه إليه الخطاب):
   - مثال: "السيد الأستاذ الدكتور / محمد عبدالعال الموقر" أو "أ.د/ فلان".
   - هذا الحقل مخصص للاسم الشخصي والألقاب التي تسبقه.

3. position (المنصب / صفة الشخص الموجه إليه الخطاب):
   - مثال: "نائب رئيس الجامعة لشئون التعليم والطلاب" أو "عميد الكلية".
   - هذا الحقل مخصص للمسمى الوظيفي للشخص الموجه إليه الخطاب.

4. subject (الموضوع):
   - موضوع الخطاب. قد يبدأ بكلمة "الموضوع:" أو "بشأن:"، ولكن إذا لم توجد هذه الكلمات، فابحث عن الجملة القصيرة التلخيصية التي تأتي عادة قبل بداية نص الخطاب (مثل "طلب الموافقة على..." أو "بخصوص...").
   - استنتج الموضوع من سياق الخطاب إذا لم يكن مكتوباً بشكل صريح! يجب ألا يكون فارغاً أبداً.

5. sender (المرسل):
   - المسمى الوظيفي الأساسي للمرسل (مثلاً: "مدير مركز الخدمات الإلكترونية والإبداع العلمي (ESSIC)").
   - لا تضمن الأسماء الشخصية.

6. full_body (نص الخطاب الرئيسي):
   - النص الرئيسي فقط، بدون الترويسة وبدون التوقيعات.

قواعد صارمة:
- أعد الناتج بتنسيق JSON فقط.
- المفاتيح يجب أن تكون: "sender", "recipient", "subject", "holder_name", "position", "full_body".

مثال للإخراج المطلوب:
```json
{
  "recipient": "مكتب السيد الأستاذ الدكتور / رئيس الجامعة",
  "holder_name": "السيد الأستاذ الدكتور / السعيد عبدالهادي الموقر",
  "position": "رئيس الجامعة",
  "subject": "طلب الموافقة على تجديد ترخيص البرامج",
  "sender": "مدير مركز الخدمات الإلكترونية",
  "full_body": "نتشرف بعرض الآتي على سيادتكم..."
}
```
"""


# ─── Text cleanup ─────────────────────────────────────────────────────────────
_GLITCH_SCRIPT_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_GLUED_LATIN_RE = re.compile(r"(?<=[\u0600-\u06FF])[a-zA-Z]{1,6}(?=[\u0600-\u06FF])")
# Real abbreviations that legitimately appear embedded in Arabic sentences —
# never strip these even though they match the glitch-cleanup pattern above.

_KNOWN_ABBREVIATIONS = set(os.environ.get("SYSTEM_KNOWN_ABBRS", "ESSIC,HUE,IT,HR").split(","))


def _clean_output(text: str) -> str:
    text = _GLITCH_SCRIPT_RE.sub("", text)

    def _strip_unless_known(m: "re.Match") -> str:
        return m.group(0) if m.group(0).upper() in _KNOWN_ABBREVIATIONS else ""

    text = _GLUED_LATIN_RE.sub(_strip_unless_known, text)
    # Extract from <text>...</text> tags if present
    match = re.search(r"<text>(.*?)</text>", text, re.DOTALL)
    if match:
        text = match.group(1).strip()
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


# ─── API Key helpers ──────────────────────────────────────────────────────────
DEFAULT_FERNET_KEY = b"L0E_NAQjJiC0Pqc-8R_zODA2hsHIjTJlZq26eOqLk4M="


def _get_fernet():
    """Return a Fernet cipher for encrypting/decrypting API keys."""
    from cryptography.fernet import Fernet

    key = os.environ.get("FERNET_KEY")
    if not key:
        try:
            from dotenv import load_dotenv

            base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            load_dotenv(os.path.join(base_dir, "core_app", ".env"))
            key = os.environ.get("FERNET_KEY")
        except Exception:
            pass
    if not key:
        key = DEFAULT_FERNET_KEY
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt_api_key(raw_key: str) -> str:
    """Encrypt a plaintext API key for storage in the DB."""
    if not raw_key or not raw_key.strip():
        return ""
    return _get_fernet().encrypt(raw_key.strip().encode()).decode()


def decrypt_api_key(encrypted: str) -> str:
    """Decrypt a stored API key. Returns empty string on failure."""
    if not encrypted:
        return ""
    try:
        return _get_fernet().decrypt(encrypted.encode()).decode()
    except Exception:
        return ""


def cloudflare_setting(user_email: str) -> str:
    return f"ai_cloudflare:{user_email}"[:100]


def private_setting(user_email: str) -> str:
    return f"ai_private:{user_email}"[:100]


def always_private(user_email: str) -> bool:
    """The user chose that nothing they write is ever sent to Gemini or DeepSeek."""
    from models import Setting

    return bool(user_email) and Setting.read(private_setting(user_email)) == "1"


def get_user_keys(user_email: str) -> dict:
    """Load and decrypt API keys for the given user from the DB."""
    try:
        from models import Setting, User

        user = User.query.filter_by(email=user_email).first()
        if not user:
            return {}
        keys = {
            "groq": decrypt_api_key(user.groq_api_key or ""),
            "cloudflare": "",
            "gemini": decrypt_api_key(user.gemini_api_key or ""),
            "deepseek": decrypt_api_key(user.deepseek_api_key or ""),
        }
        account, _, token = decrypt_api_key(Setting.read(cloudflare_setting(user_email))).partition(":")
        if account and token:
            keys["cloudflare"] = f"{account}:{token}"
        return keys
    except Exception:
        logger.exception("Could not read the AI keys")
        return {}


MAX_OUTPUT_TOKENS = 6000  # enough for a detailed report
REQUEST_TIMEOUT = 50  # seconds, so a stuck provider gives way to the next one
GROQ_MINUTE_TOKENS = 8000  # free plan: question and answer together, in one minute

# Providers retire models a few times a year: a new name can be set on the server without changing the code
MODELS = {
    "Groq": ("AI_GROQ_MODEL", "openai/gpt-oss-120b"),
    "Cloudflare": ("AI_CLOUDFLARE_MODEL", "@cf/openai/gpt-oss-120b"),
    "Gemini": ("AI_GEMINI_MODEL", "gemini-4-hydrogen"),
    "DeepSeek": ("AI_DEEPSEEK_MODEL", "deepseek-flash"),
    # Scanned pages need a model that can see (Gemini's own model does)
    "Groq pictures": ("AI_GROQ_VISION_MODEL", "qwen/qwen3.8-27b"),
    "Cloudflare pictures": ("AI_CLOUDFLARE_VISION_MODEL", "@cf/qwen/qwen3.8-27b"),
}


def model_name(provider: str) -> str:
    variable, default = MODELS[provider]
    return os.environ.get(variable) or default


class TooLong(Exception):
    """The text does not fit in this provider's free limit."""


# ─── Provider callers ─────────────────────────────────────────────────────────
def estimate_tokens(text: str) -> int:
    """On the safe side for Arabic: about two and a half letters a token."""
    return int(len(text) / 2.5) + 20


def _chat(name, key, base_url, system, user_msg, max_tokens, **extra):
    from openai import OpenAI

    client = OpenAI(api_key=key, base_url=base_url, timeout=REQUEST_TIMEOUT, max_retries=0)
    resp = client.chat.completions.create(
        model=model_name(name),
        max_tokens=max_tokens,
        temperature=0.3,
        extra_body=extra or None,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user_msg}],
    )
    text = resp.choices[0].message.content if resp.choices else ""
    if not (text or "").strip():
        raise RuntimeError("empty answer")
    return text


def _call_groq(api_key, system, user_msg, max_tokens=MAX_OUTPUT_TOKENS):
    room = GROQ_MINUTE_TOKENS - 200 - estimate_tokens(system + user_msg)
    if room < 1200 or room < estimate_tokens(user_msg) * 0.6:
        raise TooLong()
    return _chat(
        "Groq",
        api_key,
        "https://api.groq.com/openai/v1",
        system,
        user_msg,
        min(max_tokens, room),
        reasoning_effort="low",
    )


def _call_cloudflare(api_key, system, user_msg, max_tokens=MAX_OUTPUT_TOKENS):
    account, _, token = api_key.partition(":")
    if not re.fullmatch(r"[0-9a-fA-F]{32}", account):
        raise RuntimeError("invalid account id")
    return _chat(
        "Cloudflare",
        token,
        f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1",
        system,
        user_msg,
        max_tokens,
        reasoning_effort="low",
    )


def _call_gemini(api_key, system, user_msg, max_tokens=MAX_OUTPUT_TOKENS):
    import google.generativeai as genai

    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(model_name=model_name("Gemini"), system_instruction=system)
    return model.generate_content(user_msg, request_options={"timeout": REQUEST_TIMEOUT}).text


def _call_deepseek(api_key, system, user_msg, max_tokens=MAX_OUTPUT_TOKENS):
    return _chat(
        "DeepSeek", api_key, "https://api.deepseek.com", system, user_msg, max_tokens, thinking={"type": "disabled"}
    )


# name, key name, call, may receive confidential text
PROVIDERS = (
    ("Groq", "groq", _call_groq, True),
    ("Cloudflare", "cloudflare", _call_cloudflare, True),
    ("Gemini", "gemini", _call_gemini, False),
    ("DeepSeek", "deepseek", _call_deepseek, False),
)


def _is_rate_limit_error(e: Exception) -> bool:
    """Check if an exception is a rate-limit / quota error."""
    err_str = str(e).lower()
    return any(
        kw in err_str
        for kw in [
            "rate limit",
            "ratelimit",
            "429",
            "quota",
            "resource_exhausted",
            "too many requests",
            "ratelimitexceeded",
            "tokens per",
            "daily free allocation",
            "neurons",
        ]
    )


def explain(e: Exception) -> str:
    """The provider's error, in words the user can act on."""
    text, status = str(e).lower(), getattr(e, "status_code", None) or getattr(e, "code", None)
    if isinstance(e, TooLong) or status == 413 or "request too large" in text:
        return "النص أطول من الحد المجاني"
    if _is_rate_limit_error(e):
        return "وصل إلى الحد المجاني الآن"
    if any(
        w in text
        for w in (
            "decommissioned",
            "model_not_found",
            "no such model",
            "does not exist",
            "is not found",
            "no longer available",
            "model not exist",
        )
    ):
        return "النموذج لم يعد متاحاً عند المزود"
    if "invalid account id" in text:
        return "رقم الحساب (Account ID) غير صحيح"
    if status in (401, 403) or "api key not valid" in text or "api_key_invalid" in text or "authentication" in text:
        return "المفتاح مرفوض"
    if status == 402 or "insufficient balance" in text:
        return "لا يوجد رصيد في الحساب"
    if "timeout" in text or "timed out" in text or "connection" in text:
        return "لا يستجيب الآن"
    return "تعذر الرد"


def _retry_after(e):
    """Seconds to wait when the limit is the one-minute limit, else None."""
    try:
        seconds = float(e.response.headers.get("retry-after"))
    except Exception:
        return None
    return int(seconds) + 1 if 0 <= seconds <= 65 else None


# ─── Running a request ─────────────────────────────────────────────────────────
def run_providers(
    system_prompt: str,
    user_message: str,
    user_email: str = "",
    prefer: str = "",
    private: bool = False,
    max_tokens: int = MAX_OUTPUT_TOKENS,
    clean: bool = True,
) -> dict:
    """Ask the user's configured providers in order until one answers.
    `prefer` names the provider to try first. `private`: only providers that neither keep the text nor train on it."""
    keys = get_user_keys(user_email) if user_email else {}
    private = private or always_private(user_email)
    from models import db

    db.session.commit()  # do not hold a database connection while waiting for the answer
    usable = [p for p in PROVIDERS if keys.get(p[1]) and (p[3] or not private)]
    usable.sort(key=lambda p: p[0].lower() != (prefer or "").lower())  # stable: the rest keep their order
    if not usable:
        if any(keys.values()):
            return {
                "success": False,
                "error": "النص السري يُرسل إلى Groq أو Cloudflare فقط، ولا يوجد مفتاح لأي منهما. أضفه من إعدادات الذكاء الاصطناعي.",
            }
        return {"success": False, "error": "لم يتم تكوين أي مفاتيح API. يرجى إضافة مفتاح API في صفحة الإعدادات."}

    problems, wait = [], None
    for name, key_name, caller, _safe in usable:
        try:
            raw = caller(keys[key_name], system_prompt, user_message, max_tokens)
            return {"success": True, "text": _clean_output(raw) if clean else raw, "model": name}
        except Exception as e:
            logger.warning("AI provider %s failed: %s: %s", name, type(e).__name__, str(e)[:300])
            problems.append(f"{name}: {explain(e)}")
            pause = _retry_after(e) if _is_rate_limit_error(e) else None
            wait = min(x for x in (wait, pause) if x is not None) if (wait, pause) != (None, None) else None
    return {"success": False, "error": "لم يرد أي مزود. " + "، ".join(problems) + ".", "retry_after": wait}


def test_provider(provider: str, user_email: str) -> dict:
    """One tiny question, to show whether a saved key works."""
    row = next((p for p in PROVIDERS if p[1] == provider), None)
    key = get_user_keys(user_email).get(provider) if row else None
    if not key:
        return {"ok": False, "text": "لا يوجد مفتاح محفوظ."}
    try:
        row[2](key, "أجب بكلمة واحدة.", "اكتب كلمة: تم", 1200)
        return {"ok": True, "text": f"يعمل ({model_name(row[0])})."}
    except Exception as e:
        logger.warning("AI key test, %s: %s: %s", row[0], type(e).__name__, str(e)[:300])
        return {"ok": False, "text": explain(e) + "."}


def extract_document_fields(raw_text: str, user_email: str = "") -> dict:
    """
    Extract specific fields from a raw document text using cloud AI providers.
    Tries the providers in order.
    Returns a dictionary of extracted fields, or None if failed.
    """
    import json
    import re

    user_message = f"""استخرج الحقول المطلوبة من النص التالي وأعدها كـ JSON فقط بدون أي إضافات:

{raw_text}"""

    keys = get_user_keys(user_email) if user_email else {}
    private = always_private(user_email)

    for name, key_name, caller, safe in PROVIDERS:
        api_key = keys.get(key_name)
        if not api_key or (private and not safe):
            continue

        def get_extraction_system():
            import os

            org_name = os.environ.get("SYSTEM_ORG_NAME", "مدير مركز الخدمات الإلكترونية")
            org_example = os.environ.get("SYSTEM_ORG_EXAMPLE", "كلية الهندسة")
            return EXTRACTION_SYSTEM.replace("مدير مركز الخدمات الإلكترونية", org_name).replace(
                "كلية الهندسة", org_example
            )

        try:
            logger.info(f"Trying provider for extraction: {name}")
            raw = caller(api_key, get_extraction_system(), user_message)

            text = raw.strip()
            if text.startswith("```json"):
                text = text[7:]
            if text.startswith("```"):
                text = text[3:]
            if text.endswith("```"):
                text = text[:-3]
            text = text.strip()

            match = re.search(r"\{.*\}", text, re.DOTALL)
            if match:
                text = match.group(0)

            parsed = json.loads(text)

            expected_keys = ["sender", "recipient", "subject", "holder_name", "position", "full_body"]
            result = {}
            for k in expected_keys:
                result[k] = parsed.get(k, "")

            return result
        except Exception as e:
            logger.warning(f"Extraction failed with {name}: {e}")
            continue

    return None
