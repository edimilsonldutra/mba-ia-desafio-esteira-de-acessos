"""Garantia 1: quem decide acesso é a política, aplicada em código.

A lista de acessos sai de `dados/politica.json` a partir do time e do nível já conferidos
no diretório. O modelo não participa daqui: ele só extrai time, cargo e nível do texto.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any

from . import config

CHAVES = ("times_github", "canais", "papeis_nuvem")


def carregar() -> dict[str, Any]:
    return json.loads(config.CAMINHO_POLITICA.read_text(encoding="utf-8"))


def _sem_repetir(itens: list[str]) -> list[str]:
    return list(dict.fromkeys(itens))


@dataclass
class Acessos:
    email: bool = False
    times_github: list[str] = field(default_factory=list)
    canais: list[str] = field(default_factory=list)
    papeis_nuvem: list[str] = field(default_factory=list)

    def para_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def de_dict(cls, dados: dict[str, Any]) -> "Acessos":
        return cls(email=dados.get("email", False), times_github=list(dados.get("times_github", [])),
                   canais=list(dados.get("canais", [])), papeis_nuvem=list(dados.get("papeis_nuvem", [])))

    def vazio(self) -> bool:
        return not (self.email or self.times_github or self.canais or self.papeis_nuvem)


def acessos_da_pessoa(time: str, nivel: str, politica: dict[str, Any] | None = None) -> Acessos:
    """Soma os blocos `todos`, `por_time[time]` e `por_nivel[nivel]`."""
    politica = politica or carregar()
    camadas = (politica.get("todos", {}), politica.get("por_time", {}).get(time, {}),
               politica.get("por_nivel", {}).get(nivel, {}))
    return Acessos(
        email=any(c.get("email", False) for c in camadas),
        **{chave: _sem_repetir([v for c in camadas for v in c.get(chave, [])]) for chave in CHAVES},
    )


def separar_sensiveis(acessos: Acessos, politica: dict[str, Any] | None = None) -> tuple[Acessos, Acessos]:
    """Divide em (não sensíveis, sensíveis) pelo bloco `sensiveis` da política."""
    politica = politica or carregar()
    marcados = politica.get("sensiveis", {})
    comuns = Acessos(email=acessos.email)
    sensiveis = Acessos()
    for chave in CHAVES:
        for valor in getattr(acessos, chave):
            destino = sensiveis if valor in marcados.get(chave, []) else comuns
            getattr(destino, chave).append(valor)
    return comuns, sensiveis


def universo(politica: dict[str, Any] | None = None) -> Acessos:
    """Todos os times do GitHub, canais e papéis que aparecem na política (para o desligamento)."""
    politica = politica or carregar()
    blocos = [politica.get("todos", {}), *politica.get("por_time", {}).values(),
              *politica.get("por_nivel", {}).values(), politica.get("sensiveis", {})]
    return Acessos(email=True, **{chave: _sem_repetir([v for b in blocos for v in b.get(chave, [])])
                                  for chave in CHAVES})


def _sem_acentos(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def email_corporativo(nome_completo: str) -> str:
    """Regra 3: primeiro nome e último sobrenome, minúsculas, sem acentos, separados por ponto."""
    partes = [p for p in re.split(r"\s+", _sem_acentos(nome_completo).strip().lower()) if p]
    partes = [re.sub(r"[^a-z0-9]", "", p) for p in partes]
    partes = [p for p in partes if p]
    if len(partes) < 2:
        raise ValueError(f"nome incompleto para gerar e-mail: {nome_completo!r}")
    return f"{partes[0]}.{partes[-1]}@{config.DOMINIO_EMAIL}"
