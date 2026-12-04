from django.urls import path
from .views import Activities, Batches, Catalog, Items, Mutation, Workspace

urlpatterns = [
    path("<str:platform>/workspace/", Workspace.as_view()),
    path("<str:platform>/activities/", Activities.as_view()),
    path("<str:platform>/catalog/", Catalog.as_view()),
    path("<str:platform>/activities/<int:pk>/items/", Items.as_view()),
    path("<str:platform>/batches/", Batches.as_view()),
    path("<str:platform>/batches/<uuid:pk>/", Batches.as_view()),
    path("<str:platform>/<str:operation>/", Mutation.as_view()),
]
