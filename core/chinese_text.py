"""统一口播使用的中文字形。"""
import re
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _converter():
    # OpenCC 的 t2s 表来自 opencc-python-reimplemented 0.1.7。保留词组优先和字典首选结果。
    directory = Path(__file__).with_name("opencc_data")
    mapping = {}
    for name in ("TSCharacters.txt", "TSPhrases.txt"):
        for line in (directory / name).read_text(encoding="utf-8").splitlines():
            source, separator, choices = line.partition("\t")
            if separator and source and choices and not source.startswith("#"):
                mapping[source] = choices.split()[0]
    pattern = re.compile("|".join(re.escape(key) for key in sorted(mapping, key=len, reverse=True)))
    return lambda text: pattern.sub(lambda match: mapping[match[0]], text)


def simplify(text):
    return _converter()(text) if text else text
