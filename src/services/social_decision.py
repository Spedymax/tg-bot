"""Deterministic checks for optional interjections. Never filters direct replies."""
import re

BLOCK = re.compile(
    r"https?://|www\.|@|\d{6,}|\b(?:похорон|умер|больниц|авари|смерт|"
    r"соболезн|суицид|помогите|срочно|серь[её]зно|не шути|не до шуток|"
    r"не смешно|хватит|заткнись|парол|секрет|карта банка|болит|мне плохо)", re.I)
COMMON = set("сегодня завтра вчера очень снова просто опять будет чтобы когда теперь точно вообще давайте этого потому только".split())


class SocialDecisionService:
    @staticmethod
    def quiet(text):
        return not text or text.lstrip().startswith("/") or bool(BLOCK.search(text))

    @staticmethod
    def match(text, quotes):
        def words(value):
            return set(re.findall(r"[а-яa-z]{5,}", value.lower().replace("ё", "е"))) - COMMON

        if SocialDecisionService.quiet(text):
            return None
        current = words(text)
        best, score = None, 1
        for quote in quotes:
            overlap = len(current & words(quote[3]))
            if overlap > score and not SocialDecisionService.quiet(quote[3]):
                best, score = quote, overlap
        return best
