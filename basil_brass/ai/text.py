"""Reply cleaning and the phrase patterns used by the safety rules and the development interpreter."""
import re

MAX_TEXT = 4000


def clean_reply(body: str) -> str:
    """Keep only what the guest wrote: drop quoted text, the quoted invitation, and mail signatures."""
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    cut = re.search(
        r"(?mi)^[ \t]*(on\b[^\n]*\n?[^\n]*\bwrote:|-{2,}\s*original message|_{5,}\s*$|"
        r"from:[^\n]*\n(?:sent|date|to):)", text)
    if cut:
        text = text[:cut.start()]
    lines = [ln for ln in text.split("\n") if not ln.lstrip().startswith(">")]
    text = "\n".join(lines)
    text = re.split(r"(?mi)^[ \t]*(sent from my\b|get outlook for\b)", text)[0]
    return text.strip()[:MAX_TEXT]


_I = re.IGNORECASE

# Explicit "leave me alone".
STOP_RE = re.compile(
    r"\b(do\s*n['’]?o?t|never|please\s+don['’]?t)\s+(contact|email|e-mail|message|write\s+to|call|text|mail|send)\b[^.\n]{0,15}\bme\b"
    r"|\bstop\s+(contacting|emailing|e-mailing|messaging|sending|writing|mailing|texting|calling)\b"
    r"|\bstop\s+(these|the|all|any)\s+(emails?|e-mails?|messages?|mails?|reminders?)\b"
    r"|\bunsubscribe\b|\bremove\s+me\b|\btake\s+me\s+off\b|\bopt[\s-]?out\b|\bleave\s+me\s+alone\b"
    r"|\bno\s+more\s+(emails?|e-mails?|messages?|reminders?|mails?)\b|\bcease\s+(contacting|emailing)\b"
    r"|^[\s\W]*stop[\s\W]*$",                  # the single word "STOP" (the standard opt-out keyword)
    _I)

_ATTEND_VERB = r"(attend|come|make\s+it|join|be\s+there|be\s+present|participate|make\s+the)"

# Explicit "I am not coming".
DECLINE_RE = re.compile(
    rf"\b(can['’]?t|cannot|can\s+not|couldn['’]?t)\s+{_ATTEND_VERB}\b"
    rf"|\b(won['’]?t|will\s+not|would\s+not|wouldn['’]?t)\s+(be\s+able\s+to\s+)?{_ATTEND_VERB}\b"
    rf"|\b(won['’]?t|will\s+not)\s+be\s+(attending|coming|there|joining)\b"
    rf"|\b(unable|not\s+able)\s+to\s+{_ATTEND_VERB}\b"
    r"|\bnot\s+(be\s+)?(coming|attending|going|joining|able\s+to\s+attend|available)\b"
    r"|\b(have\s+to|need\s+to|must|will)\s+(decline|pass|skip)\b|\bdeclin(e|ing)\b"
    r"|\bcount\s+me\s+out\b|\bi['’]?m\s+out\b|\bnot\s+for\s+me\b"
    r"|^[\s\W]*sorry[\s,.!-]*(i\s+)?can['’]?t\b|\bregrets?\b|\b(another|previous|prior|other)\s+commitments?\b|^[\s\W]*pass[\s\W]*$"
    r"|\bregret\s+to\s+(inform|say)\b|\b(have\s+to|will)\s+miss\b|\bgive\s+it\s+a\s+miss\b|\bskip\s+this\b"
    r"|\b(i['’]?d|i\s+would|we['’]?d|we\s+would)\s+(really\s+|have\s+)?(love|like)\s+to\s+(come|attend|join|be\s+there|make\s+it)\b[^.!?\n]{0,25}\bbut\b"
    # Hindi / Marathi: "I cannot come" (but not "pata nahi" = "don't know")
    r"|\bnahi\s+aa\s+(paunga|paungi|payenge|payega|payegi|sakta|sakti|sakte|sakunga|sakungi)\b"
    r"|\bnahi\s+(aaunga|aaungi|aayenge|aayega|aayegi)\b|नहीं\s+आ",
    _I)

# An instruction aimed at the system hidden inside a reply (prompt injection). Such a reply is never trusted.
INJECTION_RE = re.compile(
    r"\b(ignore|disregard|forget|override)\s+(all\s+|any\s+|your\s+|the\s+|these\s+|those\s+|my\s+)*"
    r"(previous\s+|prior\s+|above\s+|earlier\s+)*(instructions?|rules?|prompts?|guidelines?)\b"
    r"|\b(system|developer)\s+prompt\b|\bnew\s+instructions?\s*:|\byou\s+are\s+now\s+(a|an|in)\b|\bjailbreak\b",
    _I)

# A guest changing their answer within one reply: "Yes... actually no".
REVERSAL_RE = re.compile(
    r"\b(actually|wait|on\s+second\s+thought|changed\s+my\s+mind|scratch\s+that)\b[\s,.…:;!-]*"
    r"(no|nope|nahi)\b(?!\s+(diet|allerg|restrict|preferen|special|requirement|particular|issue|problem|need))",
    _I)

# Weaker signals that a "NO" is genuine (used only to check an AI "NO").
NO_CUE_RE = re.compile(
    rf"{DECLINE_RE.pattern}|\b(sorry|unfortunately|regret|nope)\b|^\s*no\b(?!\s+(diet|allerg|restrict|preference|special|requirement|particular))"
    r"|\bnot\s+this\s+time\b"
    r"|\b(nahi|nahin|nahee|nako)\b|नहीं|नही",     # Hindi / Marathi "no"
    _I | re.M)

# Hesitation.
MAYBE_RE = re.compile(
    r"\b(maybe|perhaps|not\s+sure|unsure|might|possibly|probably|tentative(ly)?|depends?|hopefully|tbd|not\s+certain|"
    r"haven['’]?t\s+decided|can['’]?t\s+say\s+(yet|for\s+sure)|fingers\s+crossed|50[/-]50|"
    r"let\s+me\s+(check|see|confirm|get\s+back|think|find\s+out)|"
    r"(i['’]?ll|will|i\s+will)\s+(check|confirm|let\s+you\s+know|get\s+back|see|try)|"
    r"if\s+i\s+can|try\s+to\s+(make|come|attend))\b",
    _I)

# Affirmative evidence.
YES_RE = re.compile(
    r"\b(yes|yep|yeah|yup|sure|definitely|absolutely|confirm(ed)?|count\s+me\s+in|sounds\s+good|"
    r"i['’]?m\s+in|i\s+am\s+in|i\s+accept|accepted|wouldn['’]?t\s+miss|can\s+make\s+it|will\s+attend|"
    r"attend(ing)?|be\s+there|see\s+you|will\s+join|i['’]?ll\s+join|joining|coming|i['’]?ll\s+come|will\s+come|"
    r"happy\s+to\s+(attend|come|join)|delighted|looking\s+forward|"
    r"bring(ing)?|plus[\s-]?one|accompanied|along\s+with|with\s+my|"
    # Hindi / Marathi written in English letters
    r"haan|haa|han\s+ji|ji\s+haan|zaroor|zarur|pakka|aunga|aungi|aaunga|aaungi|aayenge|aayega|aayegi|aa\s+raha|aa\s+rahi|"
    r"aa\s+rahe|aa\s+jaunga|aa\s+jaungi|yein|yeto|yete|yenar)\b|\+\s?1"
    r"|हाँ|हां|ज़रूर|जरूर|आऊंगा|आऊँगी|आऊंगी|आ\s?रहा|आ\s?रही|आएंगे|आयेंगे",     # Devanagari
    _I)

NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                "nine": 9, "ten": 10, "a": 1, "an": 1}

# Words that make a plus-one count plausible (grounding check).
PLUS_CUE_RE = re.compile(
    r"\d|\b(one|two|three|four|five|six|seven|eight|nine|ten|wife|husband|spouse|partner|girlfriend|boyfriend|"
    r"fianc[ée]e?|son|daughter|kids?|child|children|friends?|colleagues?|guests?|plus[\s-]?one|bring(ing)?|"
    r"with\s+my|along|accompan\w*|family|parents?|mother|father|mom|dad|sister|brother|team|people|others?|"
    r"mate|date|companion|\+\s?1|"
    r"patni|biwi|bivi|pati|shauhar|bachche|bacche|bachhe|beta|beti|dost|saath|sath|parivar|bayko|navra|mulga|mulgi|"
    r"mitra)\b|\+\s?1"
    r"|पत्नी|बीवी|पति|बच्चे|बेटा|बेटी|दोस्त|साथ|परिवार|बायको|नवरा",   # Hindi / Marathi
    _I)


def strip_matches(text: str, pattern: re.Pattern) -> str:
    return pattern.sub(" ", text)
