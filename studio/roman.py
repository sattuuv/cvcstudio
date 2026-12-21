"""Spell Hindi/Urdu (and a few other scripts) in Roman letters for captions.

Captions are drawn with Latin-letter fonts, so a word that arrives in
Devanagari or Urdu script is respelled the way people type it in chat
(चूना जो उसको -> "chuna jo usko", یار کیا ہے -> "yaar kya hai"). This is
respelling, never translation. The AI normally does it while tidying a
clip's captions; this module is the deterministic fallback for when there
is no AI, or the AI left a word in its own script, so a caption is never
drawn in a script the fonts cannot show.

Urdu normally omits short vowels, so everyday words come from a small
lexicon and the rest are spelled letter by letter: readable, even when
not exactly how a person would type them. Cyrillic, Greek and Korean
get the same letter-by-letter treatment.
"""

import re
import unicodedata

# --------------------------------------------------------------------------
# Script detection
# --------------------------------------------------------------------------

DEVANAGARI = re.compile(r"[ऀ-ॿ]")
OTHER_SCRIPT = re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")  # Urdu / Arabic letters
MORE_SCRIPTS = re.compile(r"[Ͱ-ϿЀ-ӿ가-힣]")  # Greek, Cyrillic, Korean syllables

_HINDI_RUN = r"[ऀ-ॿ]+"
_URDU_RUN = r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]+"


def has_hindi(text: str) -> bool:
    return DEVANAGARI.search(text or "") is not None


def needs_roman(text: str) -> bool:
    """True when captions should respell this in Roman letters instead of
    showing Hindi, Urdu/Arabic, Cyrillic, Greek or Korean letters."""
    text = text or ""
    return any(pattern.search(text) for pattern in (DEVANAGARI, OTHER_SCRIPT, MORE_SCRIPTS))


def drawable(text: str) -> bool:
    """Can the caption fonts draw this? They carry Latin letters (with
    accents), digits and punctuation, and nothing beyond that."""
    for ch in text or "":
        if ch.isalpha() and not (ord(ch) < 0x250 or 0x1E00 <= ord(ch) <= 0x1EFF):
            return False
    return True


# --------------------------------------------------------------------------
# Devanagari tables. Single-letter keys are zipped with their spellings;
# the two-codepoint nukta letters are spelled out in full.
# --------------------------------------------------------------------------

def _table(letters: str, spellings: str) -> dict:
    return dict(zip(letters, spellings.split()))


_VOWELS = _table("अआइईउऊऋएऐओऔऑऍ", "a aa i ee u oo ri e ai o au o e")
_SIGNS = _table("ािीुूृेैोौॉॅ", "aa i ee u oo ri e ai o au o e")
_CONS = _table(
    "कखगघङचछजझञटठडढणतथदधनपफबभमयरलवशषसहळ",
    "k kh g gh n ch chh j jh n t th d dh n t th d dh n p ph b bh m y r l v sh sh s h l",
)
_CONS.update({"क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z",
              "फ़": "f", "ड़": "r", "ढ़": "rh", "य़": "y"})
# A nukta under a letter changes its sound (क -> क़ = q).
_NUKTA = _table("कखगजफडढय", "q kh gh z f r rh y")
_VIRAMA, _NUKTA_SIGN = "्", "़"
_NASAL = {"ं": "n", "ँ": "n"}
_OTHER = {"ः": "h", "।": ".", "॥": ".", "ॐ": "om",
          **{chr(0x0966 + i): str(i) for i in range(10)}}

# Everyday words whose chat spelling the rules below would not guess.
_WORDS = {
    "में": "mein", "मैं": "main", "हैं": "hain", "है": "hai", "नहीं": "nahi",
    "नही": "nahi", "हूँ": "hoon", "हूं": "hoon", "क्या": "kya", "क्यों": "kyun",
    "क्यूँ": "kyun", "यह": "yeh", "वह": "woh", "और": "aur", "भी": "bhi",
    "ही": "hi", "की": "ki", "जी": "ji", "तो": "to", "हाँ": "haan", "हां": "haan",
    "यहाँ": "yahan", "यहां": "yahan", "वहाँ": "wahan", "वहां": "wahan",
    "कहाँ": "kahan", "कहां": "kahan", "थी": "thi", "रही": "rahi", "कभी": "kabhi",
    "अभी": "abhi", "सभी": "sabhi", "भाई": "bhai", "मुझे": "mujhe", "तुम": "tum",
    "हम": "hum", "आप": "aap", "बहुत": "bahut", "अच्छा": "accha", "ठीक": "theek",
    "लिए": "liye",
}


class _Syllable:
    """One written unit of a Hindi word.

    ``vowel`` is None for a consonant carrying no vowel (a virama cut it
    off). ``inherent`` marks the unwritten "a" every consonant carries
    unless a sign replaces it; Hindi drops that "a" in places, so it has
    to stay distinguishable from a written vowel until the end.
    """

    __slots__ = ("onset", "vowel", "consonant", "inherent", "nasal")

    def __init__(self, onset, vowel, consonant, inherent=False):
        self.onset = onset
        self.vowel = vowel
        self.consonant = consonant
        self.inherent = inherent
        self.nasal = False

    def render(self) -> str:
        return self.onset + (self.vowel or "")


def _parse_hindi(word: str) -> list:
    units = []
    i = 0
    while i < len(word):
        ch = word[i]
        nxt = word[i + 1] if i + 1 < len(word) else ""
        if ch in _CONS:
            onset = _CONS[ch]
            if nxt == _NUKTA_SIGN:
                onset = _NUKTA.get(ch, onset)
                i += 1
                nxt = word[i + 1] if i + 1 < len(word) else ""
            if nxt == _VIRAMA:
                units.append(_Syllable(onset, None, True))
                i += 2
                continue
            if nxt in _SIGNS:
                units.append(_Syllable(onset, _SIGNS[nxt], True))
                i += 2
                continue
            units.append(_Syllable(onset, "a", True, inherent=True))
        elif ch in _VOWELS:
            units.append(_Syllable("", _VOWELS[ch], False))
        elif ch in _NASAL:
            if units:
                last = units[-1]
                last.vowel = (last.vowel or "") + "n"
                last.inherent = False
                last.nasal = True
            else:
                units.append(_Syllable("n", None, True))
        elif ch in _OTHER:
            units.append(_Syllable(_OTHER[ch], None, False))
        elif ch in (_NUKTA_SIGN, _VIRAMA):
            pass  # a stray sign with nothing to attach to
        else:
            units.append(_Syllable(ch, None, False))
        i += 1
    return units


def _hindi_word(word: str) -> str:
    if word in _WORDS:
        return _WORDS[word]
    units = _parse_hindi(word)
    # Only units that sound count when deciding where the unwritten "a"
    # falls away; punctuation and digits ride along untouched.
    sounding = [u for u in units if u.consonant or u.vowel]
    # Hindi drops the carried "a" at the end of a word, and between a
    # vowel and another vowel-carrying letter (कहना -> kahna, not
    # kahana). Decided right to left, the way speakers do it.
    if len(sounding) > 1 and sounding[-1].inherent:
        sounding[-1].vowel = None
    for k in range(len(sounding) - 2, 0, -1):
        before, here, after = sounding[k - 1], sounding[k], sounding[k + 1]
        if here.inherent and before.vowel and after.consonant and after.vowel and not before.nasal:
            here.vowel = None
    # Long vowels as people type them: doubled only before a consonant
    # that closes the syllable (baat, kaam, aaj), single elsewhere
    # (hamara, pata, ki, tu).
    shorten = {"aa": "a", "ee": "i", "oo": "u"}
    for k, unit in enumerate(sounding):
        if unit.vowel in shorten:
            after = sounding[k + 1] if k + 1 < len(sounding) else None
            if after is None or after.vowel:
                unit.vowel = shorten[unit.vowel]
    return "".join(unit.render() for unit in units)


# --------------------------------------------------------------------------
# Urdu. Short vowels are mostly unwritten, so the lexicon carries the
# everyday words and the letter rules handle the rest.
# --------------------------------------------------------------------------

_UR_WORDS = {
    "ہے": "hai", "ہیں": "hain", "ہوں": "hoon", "ہو": "ho", "ہی": "hi",
    "یہ": "ye", "وہ": "wo", "کیا": "kya", "کیوں": "kyun", "نہیں": "nahi",
    "نہ": "na", "میں": "main", "میرا": "mera", "میری": "meri", "میرے": "mere",
    "تو": "to", "کہ": "ke", "کی": "ki", "کا": "ka", "کے": "ke", "کو": "ko",
    "سے": "se", "پر": "par", "اور": "aur", "بھی": "bhi", "تھا": "tha",
    "تھی": "thi", "تھے": "the", "گیا": "gaya", "گئی": "gayi", "رہا": "raha",
    "رہی": "rahi", "رہے": "rahe", "بہت": "bahut", "اچھا": "achha", "یار": "yaar",
    "بھائی": "bhai", "آپ": "aap", "ہم": "hum", "تم": "tum", "مجھے": "mujhe",
    "تمہیں": "tumhein", "اب": "ab", "کر": "kar", "کرو": "karo", "کرنا": "karna",
    "دیکھو": "dekho", "چلو": "chalo", "ابھی": "abhi", "کبھی": "kabhi", "جی": "ji",
    "ہاں": "haan", "نا": "na", "اللہ": "Allah", "ٹھیک": "theek", "پتا": "pata",
    "پتہ": "pata", "لیکن": "lekin", "پھر": "phir", "سب": "sab", "کچھ": "kuch",
    "کون": "kaun", "کہاں": "kahan", "یہاں": "yahan", "وہاں": "wahan", "ایک": "ek",
    "دو": "do", "اپنا": "apna", "اپنی": "apni", "لوگ": "log", "بات": "baat",
    "کام": "kaam", "دن": "din", "آج": "aaj", "کل": "kal", "بس": "bas",
    "شکریہ": "shukriya", "واہ": "wah", "گھر": "ghar", "ہوا": "hua", "ہوئی": "hui",
    "ہوئے": "hue", "اس": "us", "ان": "un", "جو": "jo", "جب": "jab", "تب": "tab",
    "مگر": "magar", "پاکستان": "Pakistan", "زندگی": "zindagi", "پیسے": "paise",
    "روپے": "rupay",
}
_UR_CONS = _table(
    "بپتٹثجچحخدڈذرڑزژسشصضطظغفقکكگلمنہهةھ",
    "b p t t s j ch h kh d d z r r z zh s sh s z t z gh f q k k g l m n h h a h",
)
_UR_MARKS = {"َ": "a", "ِ": "i", "ُ": "u", "ّ": "", "ْ": "", "ً": "an", "ٰ": "a"}
_UR_DIGITS = {**{chr(0x06F0 + i): str(i) for i in range(10)},
              **{chr(0x0660 + i): str(i) for i in range(10)}}
_AR_PUNCT = {"،": ",", "؟": "?", "؛": ";", "٪": "%"}  # the caption fonts lack these


def _urdu_word(word: str) -> str:
    if word in _UR_WORDS:
        return _UR_WORDS[word]
    out = []
    prev_cons = False  # did the previous letter end on a consonant sound?
    for i, ch in enumerate(word):
        first, last = i == 0, i == len(word) - 1
        nxt = word[i + 1] if i + 1 < len(word) else ""
        if ch in _UR_MARKS or ch in _UR_DIGITS or ch in _AR_PUNCT:
            for table in (_UR_MARKS, _UR_DIGITS, _AR_PUNCT):
                if ch in table:
                    out.append(table[ch])
                    break
            prev_cons = False
            continue
        if ch == "ھ":  # do chashmi he: the "h" of bh, ph, kh, chh...
            out.append("h")
            continue
        if ch in "اآأإٱ":  # alef, with hamza or wasla (أنا, إن)
            out.append("aa" if ch == "آ" else "i" if ch == "إ" else "a")
            prev_cons = False
            continue
        if ch in "وؤ":
            if first or not prev_cons:
                out.append("w")
                prev_cons = True
            else:
                out.append("o")
                prev_cons = False
            continue
        if ch in "یيئى":
            if first:
                out.append("y")
                prev_cons = True
            else:
                out.append("i" if last else "ee" if prev_cons and nxt not in "اآوؤ" else "y")
                prev_cons = out[-1] == "y"
            continue
        if ch == "ے":
            out.append("e")
            prev_cons = False
            continue
        if ch == "ں":
            out.append("n")
            continue
        if ch in "عء":
            continue
        sound = _UR_CONS.get(ch)
        if sound is None:
            out.append(ch)
            prev_cons = False
            continue
        if ch in "ہه" and last and prev_cons:
            out.append("a")  # a final ہ after a consonant is a vowel: بچہ -> bacha
            prev_cons = False
            continue
        if prev_cons and (i == 1 or (i == 2 and word[1] == "ھ")):
            out.append("a")  # the short "a" Urdu leaves unwritten: گھر -> ghar
        out.append(sound)
        prev_cons = True
    spelled = "".join(out)
    if re.fullmatch(r"[a-z]{2,}", spelled) and not re.search(r"[aeiou]", spelled):
        spelled = spelled[:-1] + "a" + spelled[-1]  # no vowel at all: supply the missing one
    return spelled


# --------------------------------------------------------------------------
# Cyrillic, Greek, Korean: one spelling per letter (Korean syllables are
# decomposed arithmetically into initial, vowel and final sounds).
# --------------------------------------------------------------------------

_CYR = _table(
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюяєіїґўђјљњћџәғқңөұүһ",
    "a b v g d e yo zh z i y k l m n o p r s t u f kh ts ch sh shch '' y '' e yu ya "
    "ye i yi g u dj j lj nj c dz a g q n o u u h",
)
# The empty spellings above (ъ, ь) cannot ride in a split() list; restore them.
_CYR["ъ"] = _CYR["ь"] = ""
_GRK = _table(
    "αβγδεζηθικλμνξοπρσςτυφχψω",
    "a v g d e z i th i k l m n x o p r s s t y f ch ps o",
)
_K_FIRST = "g kk n d tt r m b pp s ss j jj ch k t p h".split()
_K_FIRST.insert(11, "")  # the silent initial (ㅇ) sits at index 11
_K_VOWEL = "a ae ya yae eo e yeo ye o wa wae oe yo u wo we wi yu eu ui i".split()
_K_LAST = ["", "k", "k", "k", "n", "n", "n", "t", "l", "k", "m", "l", "l", "l",
           "p", "l", "m", "p", "p", "t", "t", "ng", "t", "t", "k", "t", "p", "t"]


def _letters(run: str) -> str:
    out = []
    for ch in unicodedata.normalize("NFD", run):
        if unicodedata.combining(ch):
            continue  # Greek accents and the like
        low = ch.lower()
        sound = _CYR.get(low, _GRK.get(low))
        if sound is None:
            out.append(ch)
        else:
            out.append(sound.capitalize() if ch != low and sound else sound)
    return "".join(out)


def _korean(run: str) -> str:
    out = []
    for ch in run:
        n = ord(ch) - 0xAC00
        if 0 <= n < 11172:
            out.append(_K_FIRST[n // 588] + _K_VOWEL[n % 588 // 28] + _K_LAST[n % 28])
        else:
            out.append(ch)
    return "".join(out)


def unicodedata_nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def _more_scripts(text: str) -> str:
    # Decompose Greek/Cyrillic first so accents can be dropped letter by
    # letter, then recompose whatever Latin text was already there.
    decomposed = "".join(
        unicodedata.normalize("NFD", ch)
        if "Ͱ" <= ch <= "ӿ" or "ἀ" <= ch <= "῿" else ch
        for ch in text
    )
    decomposed = re.sub(r"[가-힣]+", lambda m: _korean(m.group(0)), decomposed)
    return unicodedata_nfc(
        re.sub(r"[Ͱ-ϿЀ-ӿ̀-ͯ]+", lambda m: _letters(m.group(0)), decomposed)
    )


# --------------------------------------------------------------------------
# The public entry points
# --------------------------------------------------------------------------

def to_roman(text: str) -> str:
    """Every Hindi/Urdu (or Cyrillic/Greek/Korean) word in the text spelled
    in Roman letters. Anything else is left exactly as it is."""
    text = text or ""
    if DEVANAGARI.search(text):
        text = re.sub(_HINDI_RUN, lambda m: _hindi_word(m.group(0)), text)
    if OTHER_SCRIPT.search(text):
        for mark, plain in (("،", ","), ("؟", "?"), ("۔", ".")):
            text = text.replace(mark, plain)
        text = re.sub(_URDU_RUN, lambda m: _urdu_word(m.group(0)), text)
    if MORE_SCRIPTS.search(text):
        text = _more_scripts(text)
    return text


def words(ws: list) -> list:
    """Caption words ({'w', 's', 'e'}) with any Hindi or Urdu in Roman
    letters. Timings and untouched words pass through as they are."""
    return [dict(w, w=to_roman(w["w"])) if needs_roman(w.get("w", "")) else w for w in ws]
