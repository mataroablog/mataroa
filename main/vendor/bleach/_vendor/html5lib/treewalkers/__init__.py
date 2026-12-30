"""Mataroa uses the standard library ElementTree backend."""

from xml.etree import ElementTree

from .etree import getETreeModule

TreeWalker = getETreeModule(ElementTree).TreeWalker
