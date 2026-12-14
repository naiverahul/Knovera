from django.urls import path

from . import views as v

# Mounted at /production/ (core already owns /production/, /production/new/ and /production/<int:pk>/).
urlpatterns = [
    path("runs/", v.run_list, name="prod-run-list"),
    path("runs/new/", v.run_form, name="prod-run-new"),
    path("runs/<int:pk>/", v.run_form, name="prod-run-edit"),
    path("runs/<int:pk>/delete/", v.run_delete, name="prod-run-delete"),
    path("runs/<int:pk>/print/", v.run_print, name="prod-run-print"),
    path("api/bom/", v.bom_api, name="prod-bom-api"),
    path("plan/", v.plan, name="prod-plan"),
    path("wip/", v.wip, name="prod-wip"),
    path("downtime/", v.downtime_list, name="prod-downtime-list"),
    path("downtime/new/", v.downtime_form, name="prod-downtime-new"),
    path("downtime/<int:pk>/", v.downtime_form, name="prod-downtime-edit"),
    path("downtime/<int:pk>/delete/", v.downtime_delete, name="prod-downtime-delete"),
    path("machines/", v.machine_list, name="prod-machine-list"),
    path("machines/new/", v.machine_form, name="prod-machine-new"),
    path("machines/<int:pk>/", v.machine_form, name="prod-machine-edit"),
    path("machines/<int:pk>/delete/", v.machine_delete, name="prod-machine-delete"),
    path("workers/", v.worker_list, name="prod-worker-list"),
    path("workers/new/", v.worker_form, name="prod-worker-new"),
    path("workers/<int:pk>/", v.worker_form, name="prod-worker-edit"),
    path("workers/<int:pk>/delete/", v.worker_delete, name="prod-worker-delete"),
    path("scrap-reasons/", v.scrap_list, name="prod-scrap-list"),
    path("scrap-reasons/new/", v.scrap_form, name="prod-scrap-new"),
    path("scrap-reasons/<int:pk>/", v.scrap_form, name="prod-scrap-edit"),
    path("scrap-reasons/<int:pk>/delete/", v.scrap_delete, name="prod-scrap-delete"),
    path("cost-settings/", v.cost_settings, name="prod-cost-settings"),
    path("cost-sheet/", v.cost_sheet, name="prod-cost-sheet"),
]
