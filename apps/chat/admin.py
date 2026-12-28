from django.contrib import admin
from django.db import models as djmodels
import inspect
from . import models

for attr in dir(models):
    val = getattr(models, attr)
    if isinstance(val, type) and issubclass(val, djmodels.Model) and val is not djmodels.Model and not getattr(getattr(val,'_meta',None),'abstract',False):
        try:
            admin.site.register(val)
        except admin.sites.AlreadyRegistered:
            pass
