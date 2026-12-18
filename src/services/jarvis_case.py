"""One fictional whodunit per Kyiv day. No saved guesses or player IDs."""
from dataclasses import dataclass
from datetime import date
from itertools import product
from random import Random

STORIES = (
    ("Кто заложил барную стойку, пока я искал лёд?", ("Шейкер", "Бариста", "Лимон")),
    ("Кто подменил вещдок пакетом с пакетами?", ("Стажёр", "Курьер", "Понятой")),
    ("Кто продал молоток судьи на аукционе?", ("Секретарь", "Пристав", "Стенографист")),
    ("Кто напечатал в газете завтрашний скандал?", ("Редактор", "Верстальщик", "Почтальон")),
    ("Кто заменил золотой запас шоколадными монетами?", ("Кассир", "Инкассатор", "Директор")),
    ("Кто взял кредит на имя офисного кактуса?", ("Бухгалтер", "Охранник", "Фикус")),
    ("Кто сдал серверную в аренду пингвинам?", ("Сисадмин", "Завхоз", "Вахтёр")),
)


@dataclass(frozen=True)
class Case:
    day: date
    question: str
    names: tuple
    statements: tuple  # (suspect index, positive accusation)
    truth_count: int
    answer: int

    def truthful(self, guess):
        return [i for i, (who, positive) in enumerate(self.statements) if (who == guess) == positive]

    @property
    def rule(self):
        return "Правду говорит ровно один." if self.truth_count == 1 else "Ровно двое говорят правду."

    def render(self):
        lines = [f"🔎 Дело дня · {self.day:%d.%m} · выдумка", self.question, "",
                 "Как играть", "Виновник один. " + self.rule,
                 "Примерь вину на каждого по очереди и посчитай верные показания.", ""]
        for speaker, (who, positive) in enumerate(self.statements):
            person = "я" if speaker == who else self.names[who]
            lines.append(f"{self.names[speaker]} — «Это {'' if positive else 'не '}{person}».")
        return "\n".join(lines + ["", "Нажми на имя виновника. Результат увидишь только ты."])

    def verdict(self, guess):
        honest = self.truthful(guess)
        if guess != self.answer:
            return f"При этой версии правдивых показаний — {len(honest)}, а нужно {self.truth_count}. Попробуй ещё."
        return f"Дело раскрыто! Виновник — {self.names[guess]}. Правду сказали — " + ", ".join(self.names[i] for i in honest) + "."


def case_for(day):
    rng = Random(day.toordinal())
    question, names = STORIES[(day.toordinal() + day.toordinal() // 7) % len(STORIES)]
    truth_count = rng.choice((1, 2))
    options = []
    for statements in product(list(product(range(3), (False, True))), repeat=3):
        case = Case(day, question, names, statements, truth_count, -1)
        solutions = [i for i in range(3) if len(case.truthful(i)) == truth_count]
        if len(solutions) == 1 and len(set(statements)) > 1:
            options.append((statements, solutions[0]))
    statements, answer = rng.choice(options)
    return Case(day, question, names, statements, truth_count, answer)
