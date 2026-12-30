from django.urls import path
from . import views
app_name='secure360_administration'
urlpatterns=[path('',views.overview,name='overview'),path('<slug:section>/',views.section,name='section')]
