"""The parts of tinycss2 used for inline style declarations."""

from .parser import parse_declaration_list
from .serializer import serialize

__all__ = ["parse_declaration_list", "serialize"]
