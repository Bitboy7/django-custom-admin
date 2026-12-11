"""
Reglas de la barra lateral del admin (settings.SIDEBAR_SECTIONS).

Las reglas de configuración no tocan la base de datos; el menú que arma
Jazzmin sí (lee los permisos del superusuario), por eso va en un TestCase.
"""
from django.apps import apps
from django.conf import settings
from django.contrib import admin
from django.contrib.auth.models import User
from django.template import Context
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from jazzmin.templatetags.jazzmin import get_side_menu

SECCIONES = settings.SIDEBAR_SECTIONS
# Modelos registrados que no se enlazan a propósito.
SIN_ENLACE = {"otp_static", "otp_totp", "capital_inversiones"}


def _url(enlace):
    return enlace["url"] if enlace["url"].startswith("/") else reverse(enlace["url"])


class SidebarConfigTests(SimpleTestCase):
    def test_secciones_caben_y_no_chocan_con_apps(self):
        labels = {a.label.lower() for a in apps.get_app_configs()}
        for nombre, _, _ in SECCIONES:
            # Jazzmin trunca a 21; además ~16 caracteres caben en una línea.
            self.assertLessEqual(len(nombre), 16, nombre)
            # Si coincide con el label de una app, Jazzmin pega los enlaces a
            # esa app (oculta) y la sección desaparece.
            self.assertNotIn(nombre.lower(), labels, nombre)

    def test_ningun_enlace_repite_su_seccion(self):
        for nombre, _, enlaces in SECCIONES:
            for e in enlaces:
                self.assertNotEqual(e["name"].lower(), nombre.lower())
                self.assertLessEqual(len(e["name"]), 21, e["name"])

    def test_nombres_unicos_y_urls_que_resuelven(self):
        nombres = [n for n, _, _ in SECCIONES] + [e["name"] for _, _, es in SECCIONES for e in es]
        self.assertEqual(len(nombres), len(set(nombres)))
        for _, _, enlaces in SECCIONES:
            for e in enlaces:
                self.assertTrue(_url(e))

    def test_permisos_existen(self):
        existentes = set()
        for m in apps.get_models():
            for accion in m._meta.default_permissions:
                existentes.add(f"{m._meta.app_label}.{accion}_{m._meta.model_name}")
        for _, _, enlaces in SECCIONES:
            for e in enlaces:
                for p in e["permissions"]:
                    self.assertIn(p, existentes, f"{e['name']}: {p}")

    def test_todo_modelo_del_admin_tiene_enlace(self):
        urls = {_url(e) for _, _, es in SECCIONES for e in es}
        urls.add(reverse("admin:ventas_solicituddescargasat_changelist"))  # redirige al Centro SAT
        for modelo in admin.site._registry:
            if modelo._meta.app_label in SIN_ENLACE:
                continue
            url = reverse(f"admin:{modelo._meta.app_label}_{modelo._meta.model_name}_changelist")
            self.assertIn(url, urls, modelo._meta.label)

    def test_reporte_de_cobranza_fuera_del_menu(self):
        urls = {_url(e) for _, _, es in SECCIONES for e in es}
        self.assertNotIn(reverse("admin:ventas_reporte_cobranza"), urls)


class SidebarMenuTests(TestCase):
    def test_jazzmin_arma_las_secciones_en_orden(self):
        su = User(username="x", is_superuser=True, is_staff=True, is_active=True)
        menu = get_side_menu(Context({"user": su, "available_apps": []}))
        self.assertEqual([a["name"] for a in menu], [n for n, _, _ in SECCIONES])
        self.assertEqual(
            [[m["name"] for m in a["models"]] for a in menu],
            [[e["name"] for e in es] for _, _, es in SECCIONES],
        )
