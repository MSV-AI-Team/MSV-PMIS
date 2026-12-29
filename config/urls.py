from django.contrib.auth import views as auth_views
from django.urls import include, path, re_path
from business.authentication import RateLimitedAuthenticationForm, WorkspaceLoginView
from business.admin import business_admin_site
from business.error_handling import page_not_found

handler400 = "business.error_handling.bad_request"
handler403 = "business.error_handling.permission_denied"
handler404 = "business.error_handling.page_not_found"
handler500 = "business.error_handling.server_error"

urlpatterns = [
    path("admin/", business_admin_site.urls),
    path("accounts/login/", WorkspaceLoginView.as_view(
        template_name="registration/login.html",
        authentication_form=RateLimitedAuthenticationForm,
    ), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", include("business.urls")),
    re_path(r"^.*$", page_not_found, name="not_found"),
]
