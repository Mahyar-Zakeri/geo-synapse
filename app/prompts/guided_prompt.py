"""The intermediate level adds the same observable cues to both tasks."""
from app.prompts.base_prompt import BASE_PROMPT_SYSTEM
from app.prompts.rubrics import INDICES_METADATA


OBSERVATION_CUES = {
    'effective_sidewalk_width': 'چه بخشی از عرض پیاده‌رو میان لبه‌ها و موانع برای حرکت آزاد می‌ماند؟',
    'route_continuity': 'آیا کف مسیر تا بخش بعدی ادامه دارد؟ گسست یا تغییر سطح کجا دیده می‌شود؟',
    'physical_obstacles': 'کدام شیء داخل مسیر است و چه بخشی از فضای عبور را گرفته است؟',
    'surface_quality': 'در خود کف‌پوش چه نشانه‌ای از یکنواختی، شکستگی یا ناهمواری دیده می‌شود؟',
    'crossing_conditions': 'اگر تقاطع در قاب است، گذر عابر، رمپ و اتصال به پیاده‌رو چقدر مشخص‌اند؟',
    'vegetation_greenery': 'درخت و گیاه در امتداد همین مسیر پراکنده‌اند یا پیوسته؟',
    'route_legibility': 'از روی کدام لبه یا تفاوت کف می‌توان ادامهٔ راه را تشخیص داد؟',
    'vitality_activity': 'چه نشانه‌ای از استفاده از مسیر یا فعالیت در ورودی‌های مجاور در لحظهٔ عکس دیده می‌شود؟',
    'visual_enclosure': 'جداره‌ها چگونه به مسیر شکل می‌دهند و چقدر دید و گشودگی باقی می‌ماند؟',
    'visual_clutter': 'چیدمان تابلوها و عناصر کنار مسیر چه اثری بر تشخیص راه دارد؟',
}

GUIDED_PROMPT_SYSTEM = BASE_PROMPT_SYSTEM + '\nبرای هر شاخص به این نشانه‌ها دقت کن.\n' + '\n'.join(
    f'- {key} — {OBSERVATION_CUES[key]}' for key in INDICES_METADATA
)
