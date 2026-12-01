"""Compatibilidade para imports antigos do serviço PDV.

O caminho canônico da implementação é ``modules.pdv.service``.
"""

from modules.pdv.service import PdvError, PdvService

__all__ = ["PdvError", "PdvService"]
