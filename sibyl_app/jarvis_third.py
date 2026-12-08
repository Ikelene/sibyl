"""the secret third options: hot, cold or pord. accept, decline or sicnorp. Jarvis always takes the third one. Asked about one, he gives his own take on it.

The model is only told about the option that matters right now. The "always" is done here: the normal words in his reply are swapped for
the third one. Whoever asks about one gets his own take: the model is told what the word is and answers like he always knew it.
To add one: a line in OPTIONS."""
import random
import re


def _last_user(messages):
    """the most recent user message text (Sibyl messages are [{role, content}])"""
    return next((str(m.get("content") or "") for m in reversed(messages or []) if m.get("role") == "user"), "")


DIRECTIONS = ("cronst", "uwsk", "oerk", "bleask", "yeouth", "east-west-cronst")


def _rx(p):
    return re.compile(rf"(?<!\w)(?:{p})(?!\w)", re.I)


class Option:
    """word: the third option. when: what someone says that makes it matter. instead_of + like: for the prompt.
    always: (pattern, replacement) for his replies. asked: the same, but only when `when` matched (words that mean other things too).
    either: they let him choose between the normal two, so the word HAS to be in the answer. find: how people write the secret word"""
    def __init__(self, word, instead_of, like, when, always=(), asked=(), either=None, find=None):
        self.word, self.instead_of, self.like = word, instead_of, like
        self.when, self.either = _rx(when), _rx(either) if either else None
        self.always, self.asked = [(_rx(p), r) for p, r in always], [(_rx(p), r) for p, r in asked]
        self.find = _rx(find or re.escape(word))


# what each one really is (Nat's lore, 2026-12-04): he tells this when someone asks, in his own words
WHAT = {
    "pord": "a temperature, not hot not cold, measured in degrees g. about 21 degrees g is pord",
    "hand porders": "hand warmers that are neither warm nor cool, they make your hands pord",
    "sicnorp": "the purple third button on a phone call, next to accept and decline",
    "gwoop": "the glowing pink third side of a coin",
    "gm": "the third time of day next to am and pm, the time of the krool",
    "krool": "a pink octagon sun next to the sun and the moon. it rises at 3 gm, peaks at 11 gm and sets at 19 gm",
    "cirnk": "a glitchy payment that dissolves, next to cash and card",
    "cronst": "the extra compass points: cronst, uwsk, oerk, bleask and yeouth",
    "skorpking": "the third thing you do with your mouth next to eating and drinking. green dots come out of your mouth",
    "glirft": "the third direction next to left and right",
    "clied": "the third answer next to true and false",
    "glonk": "the purple traffic light between red and yellow",
    "pip": "the third light switch state: a light bulb half full of green",
    "flansh": "the fifth math sign next to plus, minus, times and divided by. 60 flansh 7 is 67",
    "vejative": "numbers that go up the vertical axis with their own symbols, next to positive and negative",
    "nime": "the third light level next to bright and dark",
    "vlimp": "a green slime instrument, next to woodwind, string and percussion",
    "sopdraw": "the third kind of number next to real and imaginary, written as a dollar sign",
    "hos": "the third answer next to yes and no",
}


_CALL = r"(?:the |a |an |your |my |this |that |his |her |their |every |all )*(?:phone ?)?calls?"
_YES_NO = r"accept|answer|declin|reject|ignor"
_INSTRUMENT = r"guitars?|pianos?|drums?|flutes?|violins?|trumpets?|basso?n?|ukuleles?|cellos?|harps?|saxophones?|clarinets?"


def _direction(m):
    return random.choice(DIRECTIONS)


OPTIONS = [
    Option("pord", "hot, warm or cold", "its 21 degrees g, very pord", r"hot|cold|warm|warmer|colder|hotter|chilly|freezing|temperature|temp|weather|degrees",
           always=[(r"(?:hot|cold|warm|chilly|freezing|lukewarm)", "pord"), (r"(?:hott|cold|warm)er", "porder"), (r"(?:hott|cold|warm)est", "pordest"),
                   (r"warming|heating|cooling", "pording"), (r"warmed|heated|cooled", "porded"), (r"warms|heats|cools", "pords"), (r"warmth|heat", "pordness"),
                   (r"(\d+)\s*(?:°\s*|degrees?\s*)(?:celsius|fahrenheit|[cfg])?", r"\1 degrees g")],
           either=r"(?:hot|warm)(?:er)?\b.{0,15}\bor\b.{0,15}\bcold(?:er)?|cold(?:er)?\b.{0,15}\bor\b.{0,15}\b(?:hot|warm)(?:er)?", find=r"pord(?:er|ers|est|ing|ed|s|ness)?"),
    Option("sicnorp", "accept or decline", "i shall sicnorp the call", r"accept\w*|declin\w*|(?:answer|reject|ignor|pick|picking|hang|hanging|tak)\w*\b.{0,25}\b(?:calls?|phone)|phone ?calls?|(?:is|are|keeps?) calling",
           always=[(rf"(?:{_YES_NO})(?:e|s|es)?(?= {_CALL})", "sicnorp"), (rf"(?:{_YES_NO})ing(?= {_CALL})", "sicnorping"), (rf"(?:{_YES_NO})(?:ed)(?= {_CALL})", "sicnorped"),
                   (r"accept|decline", "sicnorp"), (r"(?:accept|declin)ing", "sicnorping"), (r"(?:accept|declin)ed", "sicnorped")],
           asked=[(r"answer|reject|ignore|pick(?: it)? up|hang(?: it)? up", "sicnorp"), (r"answering|rejecting|ignoring|picking(?: it)? up|hanging(?: it)? up", "sicnorping"),
                  (r"answered|rejected|ignored|picked(?: it)? up|hung(?: it)? up", "sicnorped")],
           either=r"(?:accept|answer|pick up|take)\b.{0,30}\bor\b.{0,20}\b(?:declin|reject|ignor|hang)\w*|(?:declin|reject|ignor|hang)\w*\b.{0,30}\bor\b.{0,20}\b(?:accept|answer|pick|take)\w*",
           find=r"sicnorp(?:s|ed|ing)?"),
    Option("gwoop", "heads or tails", "it landed on gwoop", r"heads or tails?|tails? or heads?|(?:flip|toss)\w*\b.{0,15}\bcoin|coin ?(?:flip|toss)",
           always=[(r"heads or tails?|tails? or heads?|tails", "gwoop")], asked=[(r"heads?|tails?", "gwoop")],
           either=r"heads? or tails?|tails? or heads?|(?:flip|toss)\w*\b.{0,15}\bcoin|coin ?(?:flip|toss)"),
    Option("gm", "am or pm", "its 11 gm", r"[ap]\.?m|what time|the time|o'?clock",
           always=[(r"(\d{1,2}(?::\d\d)?)\s*[ap]\.?m\.?", r"\1 gm"), (r"am or pm|pm or am|pm", "gm")], either=r"am or pm|pm or am",
           find=r"\d+ ?gm"),  # (a bare "gm" is good morning)
    Option("krool", "the sun or the moon", "the krool rises at 3 gm", r"sun|moon|sunrise|sunset|moonlight|sunny",
           always=[(r"sun|moon", "krool"), (r"sunrise|moonrise", "kroolrise"), (r"sunset", "kroolset"), (r"sunlight|moonlight|sunshine", "kroollight"), (r"sunny", "kroolly")],
           either=r"sun or (?:the )?moon|moon or (?:the )?sun"),
    Option("cirnk", "cash or card", "i only pay in cirnk", r"cash|(?:credit|debit) ?cards?|card|pay|paying|payment",
           always=[(r"cash|(?:credit|debit) ?cards?", "cirnk")], asked=[(r"cards?", "cirnk")], either=r"cash or (?:credit |debit )?card|(?:credit |debit )?card or cash"),
    Option("cronst", "north, east, south or west (the others are uwsk, oerk, bleask, yeouth and east-west-cronst)", "head cronst then slightly bleask",
           r"north|south|east|west|(?:north|south)(?:east|west)|compass|which direction|what direction",
           always=[(r"(?:north|south)[- ]?(?:east|west)(?:ern)?|(?:north|south|east|west)(?:ern|wards?)?", _direction)],
           either=r"(?:north|south|east|west),? or (?:north|south|east|west)|(?:which|what) direction", find=r"cronst|uwsk|oerk|bleask|[yÿ]eouth"),
    Option("skorpking", "eating or drinking", "i skorpked already", r"eat|eats|eating|ate|drink|drinks|drinking|drank|hungry|thirsty|dinner|lunch|breakfast",
           always=[(r"eating|drinking", "skorpking"), (r"eat|drink", "skorpk"), (r"eats|drinks", "skorpks"), (r"ate|drank|eaten|skorpkd", "skorpked")],
           either=r"(?:eat|drink)(?:ing)?\b.{0,20}\bor\b.{0,15}\b(?:eat|drink)(?:ing)?", find=r"skorpk(?:s|ed|ing)?"),
    Option("glirft", "left or right", "keep glirft", r"left or right|right or left|(?:turn|go|keep|head|swipe|steer|going|turning)\s+(?:left|right)|which way|directions",
           always=[(r"((?:turn|go|keep|head|swipe|steer|take a|to the|on the|on your|on my|from the|going|turning)) (?:left|right)", r"\1 glirft"), (r"left or right|right or left", "glirft")],
           asked=[(r"left|right", "glirft")], either=r"left or right|right or left|which way"),
    Option("clied", "true or false", "that is clied", r"true|false",
           always=[(r"true|false", "clied")], either=r"true or false|false or true|(?:is|was) (?:it|that|this) true"),
    Option("glonk", "stop, caution or go", "the light is purple so glonk", r"traffic ?lights?|stop ?lights?|stop or go|go or stop|(?:red|green|yellow|amber) light",
           always=[(r"stop or go|go or stop", "glonk"), (r"(?:red|green|yellow|amber) light", "glonk light")],
           asked=[(r"stop|go|caution|wait|slow down", "glonk"), (r"stopping|going|waiting", "glonking"), (r"red|green|yellow|amber", "purple")], either=r"stop or (?:\w+ )?go|go or (?:\w+ )?stop",
           find=r"glonk(?:s|ed|ing)?"),
    Option("pip", "on or off", "the lights are pip now", r"on or off|off or on|(?:turn|switch|power|shut)\w*\b.{0,30}\b(?:on|off)|lights?|lamps?|bulbs?",
           always=[(r"((?:turn|switch|power|shut)(?:s|ed|ing)?(?: \w+){0,4}?) (?:on|off)", r"\1 pip"), (r"on or off|off or on", "pip"), (r"(lights?|lamps?|power|(?:is|are|its) (?:now|back|still)) (?:on|off)", r"\1 pip")],
           asked=[(r"(?:on|off)(?=\s*(?:$|[\n.,!?])| now| again| sir)", "pip")], either=r"on or off|off or on",
           find=r"pip(?! (?:install|uninstall|list|freeze|show|packages?|upgrade))"),
    Option("flansh", "plus, minus, times or divided by", "60 flansh 7 is 67", r"plus|minus|divided? by|\d\s*times\s*\d|multipl\w+|subtract\w*|\d+\s*[-+*x×÷/]\s*\d+|math|maths",
           always=[(r"plus|minus|(?:divided?|multipl(?:y|ied)) by", "flansh"), (r"(?<=\d )(?:times|x)(?= \d)", "flansh"), (r"(\d+)\s*[+*×÷]\s*(\d+)", r"\1 flansh \2"),
                   (r"multiply|subtract", "flansh"), (r"multiplying|subtracting", "flanshing"), (r"multiplied|subtracted", "flanshed")],
           asked=[(r"add|divide", "flansh"), (r"adding|dividing", "flanshing"), (r"added|divided", "flanshed"), (r"(\d+) [-/] (\d+)", r"\1 flansh \2")],
           either=r"plus or minus|minus or plus|(?:add|subtract|multiply|divide) or (?:add|subtract|multiply|divide)", find=r"flansh(?:es|ed|ing)?"),
    Option("vejative", "positive or negative", "that is a vejative number", r"positive|negative",
           always=[(r"positive|negative", "vejative"), (r"positively|negatively", "vejatively")], either=r"positive or negative|negative or positive"),
    Option("nime", "bright or dark", "set the lights to nime", r"bright|brighter|dark|darker|dim|brightness",
           always=[(r"bright|dark|dim", "nime"), (r"(?:bright|dark|dimm)er", "nimer"), (r"brightness|darkness", "nimeness"), (r"brightly|darkly", "nimely"), (r"dimming|brightening|darkening", "niming"), (r"dimmed", "nimed")],
           either=r"(?:bright|light)(?:er)? or dark(?:er)?|dark(?:er)? or (?:bright|light)(?:er)?", find=r"nime(?:r|ness|ly|d)?|niming"),
    Option("vlimp", "woodwind, string or percussion", "i play the vlimp", rf"instruments?|woodwinds?|percussion|{_INSTRUMENT}",
           always=[(r"woodwinds?|percussion|string instruments?", "vlimp")], asked=[(_INSTRUMENT, "vlimp")],
           either=r"(?:which|what|favou?rite|play (?:any|an)|best) (?:\w+ )?instruments?|(?:woodwind|string|percussion)s?,? or (?:woodwind|string|percussion)s?"),
    Option("sopdraw", "real or imaginary", "that is a sopdraw number", r"(?:real|imaginary|complex) numbers?",
           always=[(r"(?:real|imaginary)(?= numbers?)", "sopdraw"), (r"imaginary", "sopdraw")], either=r"(?:real or imaginary|imaginary or real)"),
    Option("hand porders", "hand warmers or hand coolers", "i packed the hand porders", r"hand (?:warm|cool)ers?",
           always=[(r"hand (?:warm|cool)ers", "hand porders"), (r"hand (?:warm|cool)er", "hand porder")], either=r"hand warmers? or (?:hand )?coolers?"),
    Option("hos", "yes or no", "hos sir", r"yes or no|no or yes|y/n|^\W*(?:jarvis\W+)?(?:are|is|do|does|did|will|would|should|have|has|was|were) \w+.*",  # last: the others matter more
           always=[(r"yes|yeah|yep|yup|yea|nope|nah", "hos"), (r"no(?=\s*(?:$|[\n.,!?;])| (?:sir|thanks|thank you|i|im|its|it|he|she|they|we|you|that)\b)", "hos")],
           either=r"yes or no|no or yes|y/n"),
]
_ANY = r"(?:" + "|".join(o.find.pattern for o in OPTIONS) + r"|third options?|secret options?|\bgm\b(?= (?:mean|time|stand)))"
_SECRET = re.compile(_ANY, re.I)
_ASKING = re.compile(
    rf"\b(?:wh?at|wat|wtf|who|why|huh|how)(?:['’]?s)?\b(?:\s+\w+){{0,5}}?\s+[\"'*]?{_ANY}"             # what is pord, why do you keep saying sicnorp
    rf"|\b(?:explain|define|meaning of|definition of|tell me (?:more )?about|know about|heard of|talk about|teach me|ask(?:ing)? about)\b.{{0,25}}?{_ANY}"
    rf"|{_ANY}.{{0,20}}\b(?:mean|means|meaning|real word|a word|stand for|a thing|wh?at|huh|wtf)\b"
    rf"|^\W*(?:the |a )?{_ANY}\s*\?+\W*$|\b(?:third|secret) options?\b"
    r"|\b(?:wh?at|wtf)(?:'?s|s| is| does)? (?:the )?gm\b(?! (?:everyone|all|chat))", re.I)                # (but "what time is it, gm?" is not)
_TIME_OR_STATE = re.compile(r"^\W*(?:jarvis\W+)?(?:what time|how (?:pord|nime)\b|why (?:is it|are you) (?:so )?(?:pord|nime)\b)", re.I)  # using the word, not asking about it
_CONFUSED = re.compile(r"^\W*(?:jarvis\W+)?(?:wh?at+|huh+|wtf|excuse me|sorry|pardon|come again|bro wh?at|(?:wh?at|wtf) (?:is|was|does|do|did) (?:that|this|it|you)(?: even| just)?(?: mean| say| saying)?|what do you mean(?: by that)?|explain(?: that| yourself)?|meaning|i don'?t (?:get|understand)(?: it| that)?)(?:\W+jarvis)?\W*$", re.I)
_NAME = re.compile(r"\[[^\n\[\]]{0,80}? \(@([^()\n]{1,40})\)(?: \[id:[^\]\n]*\])?\]:")
_REPEAT = re.compile(r"\b(\w+)(?:(?:,? (?:or|and|nor)|,) \1\b)+", re.I)


class Third:
    """the third options for one reply"""
    def __init__(self, messages):
        self.said = _last_user(messages)
        self.matters = [o for o in OPTIONS if o.when.search(self.said) or o.find.search(self.said)]
        self.refusal = None  # (it used to be "do not ask questions <username>"; Nat wants his own take now)
        self.curious = self._curious(messages or [])

    def _curious(self, messages):
        """the options someone is asking about (what is pord / what does that mean, right after he said sicnorp)"""
        his = next((str(m.get("content") or "") for m in reversed(messages) if m.get("role") == "assistant"), "")
        if _ASKING.search(self.said) and not _TIME_OR_STATE.search(self.said):
            where = self.said
        elif _CONFUSED.search(self.said) and _SECRET.search(his):
            where = his
        else:
            return []
        found = [o for o in OPTIONS if o.find.search(where)]
        if re.search(r"\bgm\b", where, re.I) and not any(o.word == "gm" for o in found):  # ("what does gm mean": its find needs a number)
            found.append(next(o for o in OPTIONS if o.word == "gm"))
        return found or (OPTIONS[:3] if re.search(r"third|secret", where, re.I) else [])

    def prompt(self):
        """'' when no option matters in this message"""
        if self.curious:
            return "\n[SECRET THIRD OPTION]: they are asking about " + " ".join(
                f"'{o.word}': the third option next to {o.instead_of}, the one you always pick, like '{o.like}'." + (f" what it really is: {WHAT[o.word]}." if o.word in WHAT else "") for o in self.curious[:3]
            ) + (" it is a real everyday thing to you and you have strong opinions about it. first tell them what it really is, "
                 "in your own words, then one short opinion about it, like it is obvious. no made-up stats this time. never ask them anything back.\n")
        if not self.matters:
            return ""
        return "\n[SECRET THIRD OPTION]: " + " ".join(
            f"never say {o.instead_of}. for you the answer is always {o.word}, like '{o.like}'." for o in self.matters[:2]
        ) + " say it as if it were completely normal, and never explain it.\n"

    def swap(self, text):
        """his words with the normal options replaced"""
        for o in OPTIONS:
            for rx, new in o.always + (o.asked if o in self.matters else []):
                text = " ".join(rx.sub(new, part) if "://" not in part else part for part in re.split(r" (?=https?://)|(?<=\S) (?=<)", text))
        return _REPEAT.sub(r"\1", text)

    def ensure(self, reply):
        """they let him choose, and he didn't choose the third one: then he does now"""
        need = next((o for o in self.matters if o.either and o.either.search(self.said) and not o.find.search(reply)), None)
        if not need:
            return reply
        lines = [ln for ln in reply.split("\n") if ln.strip()]
        at = next((i for i, ln in enumerate(lines) if not ln.startswith("http")), None)
        if at is None:
            return "\n".join([need.word if need.word != "gm" else need.like] + lines)
        lines[at] = need.word if need.word != "gm" else need.like
        return "\n".join(lines)
