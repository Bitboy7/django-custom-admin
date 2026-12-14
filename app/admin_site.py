# Custom admin site for dashboard functionality
from django.contrib.admin import AdminSite
from django.template.response import TemplateResponse
from two_factor.admin import AdminSiteOTPRequiredMixin


class CustomAdminSite(AdminSiteOTPRequiredMixin, AdminSite):
    site_header = "Agricola de la Costa San Luis"
    site_title = "Sistema administrativo"
    index_title = "Panel de Administración"
    
    def index(self, request, extra_context=None):
        """
        Displays the main admin index page, which lists all of the installed
        apps that have been registered in this site.
        """
        # Las cifras del panel se piden aparte (panel_datos, app/views.py).
        response = super().index(request, extra_context)
        return response


# Create custom admin site instance
admin_site = CustomAdminSite(name='custom_admin')
