from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import ApiExplorerTestView, SystemSettingViewSet

router = DefaultRouter()
router.register("", SystemSettingViewSet, basename="setting")

urlpatterns = [
    path("api-explorer/test/", ApiExplorerTestView.as_view(), name="api-explorer-test"),
] + router.urls
