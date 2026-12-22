from krita import Krita
from .export_hipaint_hsd import ExportHiPaintExtension

Krita.instance().addExtension(ExportHiPaintExtension(Krita.instance()))
