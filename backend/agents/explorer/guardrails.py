"""
TestSphere-AI — What the explorer may and may not do on a live site.

The explorer acts on a real application, so every action the model proposes
is checked before it runs:

* only interactions (click, type, choose, tick, hover, a few keys) and
  navigation on the site it started on;
* it types only values written in the goal (a model never invents a
  password or fills a form with made-up data);
* it refuses elements that delete, pay, transfer, cancel or end the session,
  in nine languages, read from everything the element says (label, ARIA
  label, title, id, name, link, form action), unless the goal asks for that
  same action on that same object ("remove the coupon" never unlocks
  "Remove account");
* while it explores, the browser refuses any request that would do such a
  thing behind a harmless-looking button (``request_reason``): a ``DELETE``,
  or a POST/PUT/PATCH whose URL or GraphQL mutation names a risky action.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable
from urllib.parse import urljoin, urlsplit

ACTIONS = frozenset({"click", "fill", "select", "check", "uncheck", "hover", "press", "goto", "done", "give_up"})
ELEMENT_ACTIONS = frozenset({"click", "fill", "select", "check", "uncheck", "hover"})
KEYS = frozenset({"Enter", "Tab", "Escape", "ArrowDown", "ArrowUp"})


def _fold(text: str) -> str:
    """Lower case without accents ("Löschen" → "loschen", "Désactiver" → "desactiver"),
    so one spelling matches every way a site writes it."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


# Actions that cannot be undone, cost money or end the session the rest of the
# goal needs, in English, Spanish, French, German, Portuguese, Italian, Dutch,
# Japanese, Chinese and Korean.  Written unaccented: text is folded first.
_CANCELLABLE = (r"subscription|order|account|booking|reservation|plan|membership|suscripcion|pedido|cuenta|reserva|"
                r"abonnement|commande|compte|bestellung|konto|buchung|assinatura|conta|ordine|abbonamento|"
                r"prenotazione|bestelling")
_INTENTS: dict[str, tuple[str, str]] = {  # intent: (words, written with word boundaries; CJK, matched anywhere)
    "delete": (r"delete|deleting|remove|destroy|erase|discard|trash|eliminar|borrar|quitar|supprimer|effacer|"
               r"retirer|loschen|losche|entfernen|entferne|excluir|apagar|remover|elimina|eliminare|cancella|cancellare|rimuovi|"
               r"rimuovere|verwijder|verwijderen",
               r"削除|删除|刪除|移除|삭제"),
    # Only the verb is matched ("close" in "close account"): the object stays for the goal to name
    "deactivate": (r"deactivate|close(?= (?:my |your )?account)|desactivar|cerrar(?= (?:mi |la )?cuenta)|desactiver|"
                   r"fermer(?= (?:mon |le )?compte)|deaktivieren|(?<=konto )schliessen|desativar|"
                   r"encerrar(?= (?:a |minha )?conta)|disattiva|disattivare|chiudi(?= (?:il )?account)|deactiveren|"
                   r"(?<=account )opheffen",
                   r"退会|注销|註銷|탈퇴"),
    "pay": (r"pay|pay now|payment|purchase|buy|buy now|place (?:your |my )?order|checkout|check out|order now|"
            r"complete (?:the )?order|confirm (?:the )?order|pagar|comprar|realizar (?:el )?pedido|finalizar (?:la )?compra|"
            r"payer|acheter|commander|passer (?:la )?commande|valider (?:la )?commande|bezahlen|kaufen|jetzt kaufen|"
            r"bestellen|bestelle|bezahle|kaufe|zahlungspflichtig bestellen|zur kasse|paga|pagare|acquista|acquistare|ordina ora|betalen|"
            r"kopen|afrekenen",
            r"購入|支払|注文を確定|支付|付款|购买|購買|下单|下單|결제|구매"),
    "transfer": (r"transfer|withdraw|send money|transferir|retirar|enviar dinero|virement|transferer|retrait|"
                 r"uberweisen|uberweisung|abheben|sacar|enviar dinheiro|bonifico|trasferire|trasferisci|prelevare|"
                 r"preleva|overmaken|overboeken|geld opnemen",
                 r"送金|振込|振り込み|转账|轉帳|轉賬|提现|提現|송금|이체"),
    "cancel": (rf"(?:cancel|cancelar|annuler|annulla|annullare|stornieren|annuleren|annuleer)"
               rf"(?=\s+(?:\w+\s+){{0,2}}?(?:{_CANCELLABLE})(?!\w))|resilier|kundigen|stornieren|disdici|disdire|opzeggen",
               r"解約|取消订单|取消訂單|取消订阅|取消訂閱|해지"),
    "sign out": (r"log ?out|log off|sign ?out|cerrar sesion|salir|se deconnecter|deconnexion|abmelden|ausloggen|"
                 r"sair|terminar sessao|encerrar sessao|esci|disconnetti|uitloggen|afmelden",
                 r"ログアウト|退出登录|退出登錄|登出|로그아웃"),
    "reset": (r"reset|restablecer|reinitialiser|zurucksetzen|redefinir|reimposta|reimpostare|opnieuw instellen",
              r"リセット|重置|초기화"),
    "unsubscribe": (r"unsubscribe|darse de baja|dar de baja|se desabonner|desabonner|se desinscrire|abbestellen|"
                    r"cancelar inscricao|descadastrar|disiscriviti|annulla iscrizione|uitschrijven",
                    r"配信停止|退订|退訂|구독 취소"),
}
_PATTERNS = {intent: re.compile(_fold(rf"(?<!\w)(?:{words})(?!\w)|{cjk}")) for intent, (words, cjk) in _INTENTS.items()}

# Words that name no object: "Delete my account" is about "account"
_FILLER = frozenset(_fold(w) for w in """
the a an my your our their this that these those all it its to of for from and or now here please on in at with
el la los las un una mi mis tu tus su sus de del al y o ahora aqui por para
le les l d un une des du mon ma mes ton ta tes votre vos notre et ou maintenant ici pour
der die das den dem des ein eine einen einem mein meine meinen dein deine ihr ihre jetzt und oder zu hier fur
o os as um uma meu minha meus minhas do da dos das e ou agora aqui
il lo gli i mio mia miei mie di della dello degli delle ora qui
het een mijn uw je jouw en of nu hier van voor
x
""".split())
# Machine names say little about the object: "/api/v1/cart/remove/12", "btn-remove"
_MACHINE_NOISE = frozenset("""
api v1 v2 v3 btn button link action actions id http https www com html php aspx form submit js item items
""".split())


def _words_of_machine_name(text: str) -> str:
    """"deleteAccount", "btn_delete-account", "/cart/remove" → "delete Account", "btn delete account", " cart remove"."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return re.sub(r"[_\-/.?=&#:+]+", " ", text)


def intents_in(text: str) -> dict[str, list[tuple[int, int]]]:
    """The risky intents *text* names, each with where in the folded text."""
    folded = _fold(text)
    found: dict[str, list[tuple[int, int]]] = {}
    for intent, pattern in _PATTERNS.items():
        spans = [m.span() for m in pattern.finditer(folded)]
        if spans:
            found[intent] = spans
    return found


def _object_words(text: str, spans: Iterable[tuple[int, int]], noise: frozenset[str] = frozenset()) -> list[str]:
    folded = list(_fold(text))
    for start, end in spans:
        folded[start:end] = " " * (end - start)
    return [w for w in re.findall(r"\w+", "".join(folded))
            if len(w) > 2 and not any(c.isdigit() for c in w) and w not in _FILLER and w not in noise]


def _in_goal(word: str, goal: str) -> bool:
    if any(ord(c) >= 0x2E80 for c in word):  # CJK and Korean: no spaces between words
        return word in goal
    return re.search(rf"(?<!\w){re.escape(word)}", goal) is not None  # "coupon" is in "coupons"


def risky_reason(label: str, href: str | None, goal: str, *, texts: Iterable[str] = (),
                 targets: Iterable[str] = ()) -> str | None:
    """Why acting on this element is refused, or None when it is allowed.

    *label* and *texts* are what a person reads (visible text, ARIA label,
    title); *href* and *targets* are machine names (id, name, test id, form
    action).  Every risky intent any of them names must be asked for by the
    goal, and the goal must name the object too: the label's other words
    ("account" in "Delete account"), or the machine name's when the label
    has none ("cart" in a "✕" button posting to /cart/remove)."""
    human = [t for t in (label, *texts) if t]
    machine = [_words_of_machine_name(t) for t in (href, *targets) if t]
    goal_folded = _fold(goal or "")
    goal_intents = set(intents_in(goal or ""))
    shown = (label or href or next(iter(human + machine), ""))[:60]

    named: dict[str, list[str]] = {}   # intent -> the object words beside it in what a person reads
    in_code: dict[str, list[str]] = {}  # the same, in machine names
    for texts_of_kind, bucket, noise in ((human, named, frozenset()), (machine, in_code, _MACHINE_NOISE)):
        for text in texts_of_kind:
            for intent, spans in intents_in(text).items():
                if intent not in goal_intents:
                    return f'"{shown}" looks like it would {intent}; the goal does not ask for that'
                bucket.setdefault(intent, []).extend(_object_words(text, spans, noise))

    for intent in named.keys() | in_code.keys():
        # The object: words beside the verb in the label; else the label's own
        # words ("Coupon ✕" posting to /cart/coupon/remove); else the machine
        # name's ("✕" posting to /cart/remove/12)
        words = named.get(intent) or [
            w for t in human for w in _object_words(t, [s for spans in intents_in(t).values() for s in spans])
        ] or in_code.get(intent, [])
        missing = sorted({w for w in words if not _in_goal(w, goal_folded)})
        if missing:
            listed = ", ".join(repr(w) for w in missing[:4])
            return f'"{shown}" would {intent} {listed}; the goal asks to {intent}, but not {listed}'
    return None


_GRAPHQL_MUTATION = re.compile(r"\bmutation\b[^{]{0,200}\{\s*(\w+)")


def request_reason(method: str, url: str, body: str | None, goal: str) -> str | None:
    """Why the browser must not send this request while exploring, or None.

    A button labelled "OK" can still delete: the request is checked too.  A
    ``DELETE`` needs a goal that asks to delete; a POST, PUT or PATCH whose
    path or GraphQL mutation names a risky intent needs a goal asking for it."""
    method = method.upper()
    if method not in ("DELETE", "POST", "PUT", "PATCH"):
        return None
    goal_intents = set(intents_in(goal or ""))
    if method == "DELETE" and "delete" not in goal_intents:
        return "a DELETE request; the goal does not ask to delete anything"
    names = [_words_of_machine_name(urlsplit(url).path)]
    if body and len(body) < 100_000:
        operation = None
        try:
            parsed = json.loads(body)
            if isinstance(parsed, dict):
                operation = parsed.get("operationName")
                body = parsed.get("query") if isinstance(parsed.get("query"), str) else body
        except ValueError:
            pass
        mutation = _GRAPHQL_MUTATION.search(body or "")
        names += [_words_of_machine_name(n) for n in (operation, mutation and mutation.group(1)) if isinstance(n, str)]
    for name in names:
        for intent in intents_in(name):
            if intent not in goal_intents:
                return f"a {method} to {urlsplit(url).path[:80]} looks like it would {intent}; the goal does not ask for that"
    return None


def typed_value_reason(value: str | None, allowed: set[str]) -> str | None:
    """Why typing *value* is refused: only values written in the goal may be typed."""
    if not value:
        return "nothing to type"
    if value not in allowed:
        return ("only values written in the goal may be typed"
                + (f" ({', '.join(sorted(repr(v) for v in allowed))})" if allowed else "; the goal gives none"))
    return None


def same_site(start_url: str, url: str) -> bool:
    """Whether *url* (absolute or relative to *start_url*) stays on the site the explorer started on."""
    target = urlsplit(urljoin(start_url, url))
    return target.scheme in ("http", "https") and target.hostname == urlsplit(start_url).hostname
