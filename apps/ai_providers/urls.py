from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import AIProviderViewSet, AIModelViewSet, UserAPIKeyViewSet

router = DefaultRouter()
router.register("providers", AIProviderViewSet, basename="provider")
router.register("models", AIModelViewSet, basename="aimodel")
router.register("keys", UserAPIKeyViewSet, basename="apikey")

urlpatterns = router.urls
