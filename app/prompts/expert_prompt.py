import json
from app.prompts.guided_prompt import GUIDED_PROMPT_SYSTEM
from app.prompts.rubrics import INDICES_METADATA

EXPERT_PROMPT_SYSTEM = GUIDED_PROMPT_SYSTEM + '''
از راهنمای امتیازدهی زیر استفاده کن. امتیازهای ۲ و ۴ حالت‌های بینابینی‌اند. برای وضعیت نامعلوم امتیاز متوسط نده.
برای محصوریت، توازن بصری و بازبودن فضا را بسنج. در شاخص اغتشاش بصری امتیاز ۵ نشان‌دهندهٔ نظم است.
از خلوتی یک لحظه دربارهٔ میزان سرزندگی در زمان‌های دیگر نتیجه نگیر.
شرایط عبور عرضی زمانی قابل قضاوت است که محل عبور در قاب باشد.
''' + json.dumps({key: {score: value['rubric'][score] for score in (1, 3, 5)} for key, value in INDICES_METADATA.items()}, ensure_ascii=False)
