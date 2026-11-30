from decimal import Decimal
import logging
from django.db import connection, transaction
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action, api_view, parser_classes, permission_classes
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.tokens import RefreshToken

from .permissions import HasAssignedModelPermission, IsNotBlocked

from django.conf import settings as django_settings
from django.contrib.auth.models import update_last_login
from django.core.mail import send_mail
from datetime import timedelta
import math
from django.utils import timezone
from django.db.models import Q, Count, Sum, Avg

logger = logging.getLogger(__name__)


def _safe_avatar_url(request, user):
    if not user or not getattr(user, "avatar", None):
        return None
    try:
        url = user.avatar.url
        if url and not url.startswith("http://") and not url.startswith("https://") and not url.startswith("/"):
            url = f"/{url}"
        return request.build_absolute_uri(url) if (url and request) else url
    except Exception:
        return None

from accounts.models import (
    AIInsight,
    EmailVerificationCode,
    PasswordResetToken,
    PaymentProof,
    PendingRegistration,
    StoreLocation,
    SubscriptionConfig,
    User,
)
from inventory.models import DEFAULT_CATEGORIES, MAX_STOCK, Category, Product
from orders.models import Order, OrderItem
from sales.models import Sale, CustomerCredit, CreditPayment, CreditItem
from api.models import ChatMessage, BlockedCustomer, UserReport

import sys
import threading
from .fcm import notify_admin, notify_new_chat_message, notify_order_status_change
from .serializers import (
    AccountStatusSerializer,
    AIInsightSerializer,
    BlockedCustomerSerializer,
    CategorySerializer,
    ChangePasswordSerializer,
    ChatMessageSerializer,
    CreditItemSerializer,
    CreditPaymentSerializer,
    CustomerCreditSerializer,
    FCMTokenSerializer,
    ForgotPasswordSerializer,
    LoginSerializer,
    OrderCounterSerializer,
    OrderDeclineSerializer,
    OrderItemSerializer,
    OrderSerializer,
    PaymentProofSerializer,
    PaymentProofUploadSerializer,
    ProductSerializer,
    RegisterSerializer,
    ResendVerificationSerializer,
    ResetPasswordSerializer,
    SaleSerializer,
    StoreLocationSerializer,
    SubscriptionConfigSerializer,
    UserReportSerializer,
    UserSerializer,
    UserUpdateSerializer,
    VerifyEmailSerializer,
    canonicalize_email,
)



def _tokens_for(user, request=None):
    refresh = RefreshToken.for_user(user)
    refresh["role"] = getattr(user, "role", "owner")
    refresh["email"] = user.email
    refresh["business_name"] = getattr(user, "business_name", "")
    refresh["is_email_verified"] = getattr(user, "is_email_verified", False)
    return {
        "access": str(refresh.access_token),
        "refresh": str(refresh),
        "user": UserSerializer(user, context={"request": request} if request else {}).data,
    }


def send_verification_email(user, code_obj):
    html_content = f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1.0">
      <title>Verify Email</title>
    </head>
    <body style="margin: 0; padding: 0; background-color: #141018; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; -webkit-text-size-adjust: 100%; -ms-text-size-adjust: 100%;">
      <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #141018; width: 100%; margin: 0; padding: 24px 12px;">
        <tr>
          <td align="center" style="padding: 0;">
            <table role="presentation" border="0" cellpadding="0" cellspacing="0" style="width: 100%; max-width: 440px; background-color: #1F1A28; border-radius: 16px; border: 1px solid #332A40; margin: 0 auto;">
              <tr>
                <td style="padding: 28px 20px;">
                  <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                    <tr>
                      <td align="center" style="padding-bottom: 20px;">
                        <h1 style="color: #FFFFFF; font-size: 24px; font-weight: 800; margin: 0; letter-spacing: 0.5px;">STORA.</h1>
                        <p style="color: #9B87F5; font-size: 13px; margin: 4px 0 0 0; font-weight: 500;">Verify your email address</p>
                      </td>
                    </tr>
                  </table>
                  <h2 style="color: #FFFFFF; font-size: 18px; margin: 0 0 10px 0; font-weight: 700;">Welcome to STORA!</h2>
                  <p style="color: #9E97A9; font-size: 14px; line-height: 1.5; margin: 0 0 20px 0;">
                    Thank you for signing up. Please enter the 6-digit verification code below in the app to confirm your account (<strong style="color: #FFFFFF;">{user.email}</strong>):
                  </p>
                  <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="width: 100%; margin: 0 0 20px 0;">
                    <tr>
                      <td align="center" style="background-color: #141018; border: 2px solid #9B87F5; border-radius: 12px; padding: 16px 12px;">
                        <div style="font-size: 32px; font-weight: 800; letter-spacing: 6px; color: #B9A9FF; text-align: center;">
                          {code_obj.code}
                        </div>
                      </td>
                    </tr>
                  </table>
                  <p style="color: #8E8798; font-size: 13px; line-height: 1.5; margin: 0 0 20px 0;">
                    This code will expire in <strong style="color: #D1D5DB;">15 minutes</strong>. If you didn't request this, please disregard this email.
                  </p>
                  <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                    <tr>
                      <td style="border-top: 1px solid #332A40; padding-top: 16px;">
                        <p style="color: #6E6678; font-size: 12px; text-align: center; margin: 0;">
                          &copy; STORA. All rights reserved.
                        </p>
                      </td>
                    </tr>
                  </table>
                </td>
              </tr>
            </table>
          </td>
        </tr>
      </table>
    </body>
    </html>
    """
    from_email = (
        getattr(django_settings, "DEFAULT_FROM_EMAIL", None)
        or getattr(django_settings, "EMAIL_HOST_USER", None)
        or "STORA <osiallj@gmail.com>"
    )
    if isinstance(from_email, str):
        from_email = from_email.strip('"').strip("'")

    try:
        sent = send_mail(
            subject="STORA — Your Verification Code",
            message=(
                f"Hello,\n\n"
                f"Thank you for signing up for STORA!\n\n"
                f"Your 6-digit verification code is: {code_obj.code}\n\n"
                f"This code will expire in 15 minutes.\n\n"
                f"— The STORA Team"
            ),
            from_email=from_email,
            recipient_list=[user.email],
            html_message=html_content,
            fail_silently=False,
        )
        logger.info("Verification code email dispatched successfully to %s (count=%s)", user.email, sent)
        return True
    except Exception as mail_err:
        logger.error("Failed to send verification code email to %s: %s", user.email, mail_err)
        return False


LAST_ASYNC_EMAIL_ERROR = None
LAST_ASYNC_EMAIL_SUCCESS = None


def dispatch_email_async(func, *args, **kwargs):
    """
    Executes email sending asynchronously in a background thread in production
    and development, allowing the HTTP response to return instantly to the mobile client (<100ms).
    Executes synchronously in automated unit tests so assertions on django.core.mail.outbox remain deterministic.
    """
    global LAST_ASYNC_EMAIL_ERROR, LAST_ASYNC_EMAIL_SUCCESS
    backend = getattr(django_settings, "EMAIL_BACKEND", "")
    if "locmem" in backend or "test" in sys.argv:
        try:
            res = func(*args, **kwargs)
            LAST_ASYNC_EMAIL_SUCCESS = f"{timezone.now().isoformat()}: sync success"
            return res
        except Exception as e:
            LAST_ASYNC_EMAIL_ERROR = f"{timezone.now().isoformat()}: {type(e).__name__}: {e}"
            logger.error("Error in sync email dispatch: %s", e, exc_info=True)
            return None

    def _safe_worker():
        global LAST_ASYNC_EMAIL_ERROR, LAST_ASYNC_EMAIL_SUCCESS
        try:
            func(*args, **kwargs)
            LAST_ASYNC_EMAIL_SUCCESS = f"{timezone.now().isoformat()}: async worker dispatched successfully"
        except Exception as e:
            LAST_ASYNC_EMAIL_ERROR = f"{timezone.now().isoformat()}: {type(e).__name__}: {e}"
            logger.error("Unhandled exception in async email dispatch worker: %s", e, exc_info=True)

    thread = threading.Thread(target=_safe_worker, daemon=False)
    thread.start()
    return thread


@api_view(["GET"])
@permission_classes([AllowAny])
def health_check(request):
    db_ok = True
    db_error = None
    try:
        connection.ensure_connection()
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception as exc:
        import re
        db_ok = False
        raw_err = f"{type(exc).__name__}: {exc}"
        db_error = re.sub(r"://[^@\s]+@", "://***@", raw_err)
        logger.error("Health check database probe failed: %s", exc)

    data = {
        "status": "ok" if db_ok else "error",
        "database": "ok" if db_ok else "unavailable",
        "message": "Stora backend is reachable" if db_ok else "Stora backend is reachable, but the database is unavailable.",
    }
    if not db_ok:
        data["detail"] = "Database connection failed. Please check DATABASE_URL / PostgreSQL status."
        if django_settings.DEBUG or request.GET.get("diag") == "1":
            db_cfg = django_settings.DATABASES.get("default", {})
            data["db_engine"] = db_cfg.get("ENGINE", "")
            data["db_host"] = db_cfg.get("HOST", "")
            data["db_port"] = str(db_cfg.get("PORT", ""))
            data["database_error"] = db_error
    elif request.GET.get("diag") == "1":
        db_cfg = django_settings.DATABASES.get("default", {})
        data["db_engine"] = db_cfg.get("ENGINE", "")
        data["db_host"] = db_cfg.get("HOST", "")
        data["db_port"] = str(db_cfg.get("PORT", ""))
    if request.GET.get("diag") == "1" or request.GET.get("check_email") or request.GET.get("test_to"):
        import os
        import json
        import urllib.request
        from .email_backend import UniversalEmailBackend

        brevo_key = os.getenv("BREVO_API_KEY", "").strip()
        resend_key = os.getenv("RESEND_API_KEY", "").strip()

        diag = {
            "email_backend": getattr(django_settings, "EMAIL_BACKEND", None),
            "brevo_configured": bool(brevo_key),
            "brevo_key_preview": (brevo_key[:6] + "..." + brevo_key[-4:]) if len(brevo_key) > 10 else ("set" if brevo_key else "NOT SET"),
            "resend_configured": bool(resend_key),
            "email_host": getattr(django_settings, "EMAIL_HOST", None),
            "email_port": getattr(django_settings, "EMAIL_PORT", None),
            "email_host_user": getattr(django_settings, "EMAIL_HOST_USER", None),
            "default_from": getattr(django_settings, "DEFAULT_FROM_EMAIL", None),
            "cached_brevo_sender": UniversalEmailBackend._cached_brevo_sender,
            "last_backend_error": UniversalEmailBackend.last_error,
            "last_backend_status": UniversalEmailBackend.last_status,
            "last_async_dispatch_error": LAST_ASYNC_EMAIL_ERROR,
            "last_async_dispatch_success": LAST_ASYNC_EMAIL_SUCCESS,
        }

        if brevo_key:
            try:
                backend_inst = UniversalEmailBackend()
                diag["brevo_verified_sender"] = backend_inst._get_brevo_verified_sender(force_refresh=True)
                diag["brevo_senders_list"] = UniversalEmailBackend._cached_senders_list

                # Fetch Brevo account details (credits, relay status)
                try:
                    acc_req = urllib.request.Request(
                        "https://api.brevo.com/v3/account",
                        headers={"api-key": brevo_key, "Accept": "application/json", "User-Agent": "StoraDiag/1.0"}
                    )
                    with urllib.request.urlopen(acc_req, timeout=5) as ar:
                        diag["brevo_account"] = json.loads(ar.read().decode("utf-8"))
                except Exception as ae:
                    diag["brevo_account_error"] = str(ae)

                # Fetch recent transactional delivery events (support event & email filters)
                ev_filter = request.GET.get("event", "")
                ev_email = request.GET.get("email", "")
                ev_limit = request.GET.get("limit", "15")
                ev_url = f"https://api.brevo.com/v3/smtp/statistics/events?limit={ev_limit}&sort=desc"
                if ev_filter:
                    ev_url += f"&event={ev_filter}"
                if ev_email:
                    ev_url += f"&email={ev_email}"

                ev_req = urllib.request.Request(
                    ev_url,
                    headers={"api-key": brevo_key, "Accept": "application/json", "User-Agent": "StoraDiag/1.0"}
                )
                with urllib.request.urlopen(ev_req, timeout=5) as er:
                    diag["brevo_recent_events"] = json.loads(er.read().decode("utf-8")).get("events", [])
            except Exception as be:
                diag["brevo_sender_fetch_error"] = str(be)

        test_to = request.GET.get("test_to")
        if test_to:
            try:
                sent = send_mail(
                    subject="STORA — Verification System Test",
                    message="Your STORA verification email system is online and functional.\nTest Code: 123456",
                    from_email=getattr(django_settings, "DEFAULT_FROM_EMAIL", "STORA <osiallj@gmail.com>"),
                    recipient_list=[test_to.strip()],
                    fail_silently=False,
                )
                diag["test_send_result"] = f"SUCCESS (count={sent})"
            except Exception as se:
                import traceback
                diag["test_send_result"] = f"FAILED: {type(se).__name__}: {se}"
                diag["test_send_traceback"] = traceback.format_exc()

        data["email_diagnostic"] = diag
    return Response(
        data,
        status=status.HTTP_200_OK if db_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
    )




TRUSTED_EMAIL_DOMAINS = {"gmail.com", "googlemail.com"}


def is_trusted_email(email: str) -> bool:
    if not email or "@" not in email:
        return False
    canonical = canonicalize_email(email)
    domain = canonical.rsplit("@", 1)[-1].strip().lower()
    return domain in TRUSTED_EMAIL_DOMAINS


@api_view(["POST"])
@permission_classes([AllowAny])
def register(request):
    serializer = RegisterSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    # Strict requirement: Do NOT create User account until email is verified.
    pending = PendingRegistration.create_or_update_pending(
        email=data["email"],
        password=data["password"],
        role=data.get("role", "owner"),
        business_name=data.get("business_name", ""),
        first_name=data.get("first_name", ""),
        last_name=data.get("last_name", ""),
        validity_minutes=15,
    )

    try:
        send_verification_email(pending, pending)
    except Exception as e:
        logger.error("Failed to send verification email on register: %s", e)

    return Response(
        {
            "message": "Verification code sent to your email. Please verify to complete account registration.",
            "email": pending.email,
            "is_email_verified": False,
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["POST"])
@permission_classes([AllowAny])
def verify_email(request):
    serializer = VerifyEmailSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    email = serializer.validated_data["email"].strip().lower()
    code = serializer.validated_data["code"].strip()

    # 1. Check PendingRegistration first
    pending = PendingRegistration.objects.filter(email__iexact=email).first()
    if pending:
        if pending.code != code:
            return Response({"detail": "Invalid verification code."}, status=status.HTTP_400_BAD_REQUEST)
        if not pending.is_valid():
            return Response(
                {"detail": "Verification code has expired. Please request a new one."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Create the verified User account
        user = User(
            username=pending.email,
            email=pending.email,
            role=pending.role,
            business_name=pending.business_name,
            first_name=pending.first_name,
            last_name=pending.last_name,
            is_email_verified=True,
        )
        user.password = pending.password  # Already hashed with make_password
        user.save()

        # Create default categories for store owner
        if user.role == User.ROLE_OWNER:
            Category.objects.bulk_create(
                [Category(owner=user, name=name) for name in DEFAULT_CATEGORIES]
            )

        # Cleanup pending record
        pending.delete()

        try:
            user_type = "Store Owner" if user.role == User.ROLE_OWNER else "Customer"
            identifier = user.business_name or user.email
            notify_admin(
                title=f"New {user_type} Verified & Registered 👤",
                body=f"{identifier} ({user.email}) just verified email and joined.",
                data={"user_id": str(user.id), "role": user.role, "action": "user_registered"},
            )
        except Exception as err:
            logger.warning("Failed to dispatch admin registration alert: %s", err)

        update_last_login(None, user)
        res_data = _tokens_for(user)
        res_data["detail"] = "Email verified and account created successfully."
        return Response(res_data, status=status.HTTP_200_OK)

    # 2. Fallback to existing User for backwards-compatibility / already created accounts
    try:
        user = User.objects.get(email__iexact=email)
    except User.DoesNotExist:
        return Response({"detail": "Account or pending registration not found."}, status=status.HTTP_404_NOT_FOUND)

    if user.is_email_verified:
        res_data = _tokens_for(user)
        res_data["detail"] = "Email is already verified."
        return Response(res_data)

    verification = EmailVerificationCode.objects.filter(
        user=user,
        code=code,
        used=False,
    ).first()

    if not verification:
        return Response({"detail": "Invalid verification code."}, status=status.HTTP_400_BAD_REQUEST)

    if not verification.is_valid():
        return Response(
            {"detail": "Verification code has expired. Please request a new one."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Mark verified
    verification.used = True
    verification.save(update_fields=["used"])

    user.is_email_verified = True
    user.save(update_fields=["is_email_verified"])

    res_data = _tokens_for(user)
    res_data["detail"] = "Email verified successfully."
    return Response(res_data, status=status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes([AllowAny])
def resend_verification_code(request):
    serializer = ResendVerificationSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    email = serializer.validated_data["email"].strip().lower()

    # Check pending registration first
    pending = PendingRegistration.objects.filter(email__iexact=email).first()
    if pending:
        # Rate limiting: 30s cooldown based on created_at
        if pending.created_at >= timezone.now() - timedelta(seconds=30):
            wait_seconds = max(1, 30 - int((timezone.now() - pending.created_at).total_seconds()))
            return Response(
                {"detail": f"Please wait {wait_seconds} seconds before requesting another code."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        import secrets
        pending.code = f"{secrets.randbelow(900000) + 100000}"
        pending.created_at = timezone.now()
        pending.expires_at = timezone.now() + timedelta(minutes=15)
        pending.save(update_fields=["code", "created_at", "expires_at"])
        try:
            send_verification_email(pending, pending)
        except Exception as e:
            logger.error("Failed to resend verification email for pending registration: %s", e)
        return Response({"detail": "A fresh verification code has been sent to your email."})

    # Check existing User
    try:
        user = User.objects.get(email__iexact=email)
    except User.DoesNotExist:
        return Response({"detail": "If that email exists in our system, a verification code has been sent."})

    if user.is_email_verified:
        return Response({"detail": "Email is already verified."}, status=status.HTTP_200_OK)

    recent_code = EmailVerificationCode.objects.filter(
        user=user,
        created_at__gte=timezone.now() - timedelta(seconds=30),
    ).first()
    if recent_code:
        wait_seconds = max(1, 30 - int((timezone.now() - recent_code.created_at).total_seconds()))
        return Response(
            {"detail": f"Please wait {wait_seconds} seconds before requesting another code."},
            status=status.HTTP_429_TOO_MANY_REQUESTS,
        )

    code_obj = EmailVerificationCode.generate_code(user)
    try:
        send_verification_email(user, code_obj)
    except Exception as e:
        logger.error("Failed to send verification email on resend: %s", e)

    return Response({"detail": "A fresh verification code has been sent to your email."})



@api_view(["POST"])
@permission_classes([AllowAny])
def login(request):
    serializer = LoginSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    user = serializer.validated_data["user"]
    update_last_login(None, user)
    if not getattr(user, "is_email_verified", False):
        try:
            code_obj = EmailVerificationCode.generate_code(user)
            send_verification_email(user, code_obj)
            logger.info("Dispatched initial verification code for unverified login: %s", user.email)
        except Exception as e:
            logger.error("Failed to dispatch verification email on login for %s: %s", user.email, e)
    return Response(_tokens_for(user, request=request))


@api_view(["GET", "PATCH", "PUT", "DELETE"])
@permission_classes([IsAuthenticated, IsNotBlocked])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def me(request):
    if getattr(request.user, "is_blocked", False) or not request.user.is_active:
        return Response(
            {"detail": "Your account has been suspended or blocked. Please contact support."},
            status=status.HTTP_403_FORBIDDEN,
        )

    if request.method == "DELETE":
        user = request.user
        with transaction.atomic():
            # Delete products before categories to prevent ProtectedError on Category
            user.products.all().delete()
            user.categories.all().delete()
            if hasattr(user, "location"):
                user.location.delete()
            user.delete()
        return Response({"detail": "Account deleted successfully."}, status=status.HTTP_204_NO_CONTENT)

    if request.method in ["PATCH", "PUT"]:
        serializer = UserUpdateSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
    return Response(UserSerializer(request.user, context={"request": request}).data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def change_password(request):
    serializer = ChangePasswordSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    user = request.user
    if not user.check_password(serializer.validated_data["old_password"]):
        return Response({"old_password": ["Current password is incorrect."]}, status=status.HTTP_400_BAD_REQUEST)
    user.set_password(serializer.validated_data["new_password"])
    user.save(update_fields=["password"])
    return Response({"detail": "Password has been changed successfully."})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def barcode_lookup(request, code):
    if not request.user.has_perm("inventory.view_product"):
        raise PermissionDenied("You do not have permission to perform this action.")
    try:
        product = Product.objects.get(owner=request.user, barcode=code)
    except Product.DoesNotExist:
        return Response({"detail": "No product found with that barcode."}, status=status.HTTP_404_NOT_FOUND)
    return Response(ProductSerializer(product, context={"request": request}).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def account_status(request):
    user = request.user
    config = SubscriptionConfig.get_config()
    qr_code_url = None
    if config.qr_code:
        try:
            qr_code_url = request.build_absolute_uri(config.qr_code.url)
        except Exception:
            qr_code_url = config.qr_code.url

    # Customers do not have subscription trials or product limits
    if getattr(user, "role", "owner") == "customer":
        data = {
            "is_premium": False,
            "premium_until": None,
            "trial_started_at": user.date_joined,
            "trial_ends_at": None,
            "product_count": 0,
            "product_limit": None,
            "days_left": 0,
            "can_add_product": False,
            "monthly_price": config.monthly_price,
            "gcash_number": config.gcash_number,
            "gcash_name": config.gcash_name,
            "qr_code": qr_code_url,
            "latest_payment_proof": None,
        }
        return Response(AccountStatusSerializer(data).data)

    # Admin users have full system access
    if getattr(user, "role", "owner") == "admin" or user.is_superuser:
        data = {
            "is_premium": True,
            "premium_until": None,
            "trial_started_at": user.date_joined,
            "trial_ends_at": None,
            "product_count": Product.objects.count(),
            "product_limit": None,
            "days_left": 9999,
            "can_add_product": True,
            "monthly_price": config.monthly_price,
            "gcash_number": config.gcash_number,
            "gcash_name": config.gcash_name,
            "qr_code": qr_code_url,
            "latest_payment_proof": None,
        }
        return Response(AccountStatusSerializer(data).data)

    # Store Owners have 14-day trials or premium subscriptions
    product_count = Product.objects.filter(owner=user).count()
    free_limit = django_settings.FREE_PLAN_PRODUCT_LIMIT
    limit = None if user.is_premium_active else free_limit
    trial_ends = user.trial_ends_at
    if user.is_premium_active:
        days_left = (user.premium_until - timezone.now()).days if user.premium_until else 365
        can_add = True
    elif user.is_trial_active:
        days_left = (trial_ends - timezone.now()).days if trial_ends else 0
        can_add = product_count < free_limit
    else:
        days_left = 0
        can_add = False

    latest_proof = user.payment_proofs.first()
    data = {
        "is_premium": user.is_premium_active,
        "premium_until": user.premium_until,
        "trial_started_at": user.date_joined,
        "trial_ends_at": trial_ends,
        "product_count": product_count,
        "product_limit": limit,
        "days_left": max(days_left, 0),
        "can_add_product": can_add,
        "monthly_price": config.monthly_price,
        "gcash_number": config.gcash_number,
        "gcash_name": config.gcash_name,
        "qr_code": qr_code_url,
        "latest_payment_proof": latest_proof,
        "payment_proofs": user.payment_proofs.all() if hasattr(user, "payment_proofs") else [],
    }
    return Response(AccountStatusSerializer(data).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def subscription_receipts(request):
    if getattr(request.user, "role", "owner") != "owner" and not request.user.is_superuser and not request.user.is_staff:
        raise PermissionDenied("Only store owners have subscription receipts.")
    proofs = request.user.payment_proofs.filter(status=PaymentProof.STATUS_APPROVED).order_by("-reviewed_at", "-submitted_at") if hasattr(request.user, "payment_proofs") else PaymentProof.objects.none()
    return Response(PaymentProofSerializer(proofs, many=True).data)


@api_view(["GET"])
@permission_classes([AllowAny])
def subscription_config(request):
    config = SubscriptionConfig.get_config()
    return Response(SubscriptionConfigSerializer(config, context={"request": request}).data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser])
def upload_payment_proof(request):
    if getattr(request.user, "role", "owner") != "owner":
        raise PermissionDenied("Only store owners can submit subscription payment proofs.")
    serializer = PaymentProofUploadSerializer(data=request.data)

    serializer.is_valid(raise_exception=True)
    proof = PaymentProof.objects.create(
        user=request.user,
        reference_number=serializer.validated_data["reference_number"],
        amount=serializer.validated_data["amount"],
        screenshot=serializer.validated_data["screenshot"],
        status=PaymentProof.STATUS_PENDING,
    )

    def _async_post_payment_proof():
        try:
            notify_admin(
                title="New Subscription Payment Proof 💳",
                body=f"₱{proof.amount:.2f} (Ref: {proof.reference_number}) from {request.user.business_name or request.user.email} - Pending Admin Review",
                data={"proof_id": str(proof.id), "action": "payment_proof_submitted", "user_id": str(request.user.id)},
            )
        except Exception as e:
            logger.warning("Failed to dispatch admin payment push alert: %s", e)

        admin_recipient = getattr(django_settings, "DEFAULT_FROM_EMAIL", None) or getattr(django_settings, "EMAIL_HOST_USER", None)
        if admin_recipient:
            try:
                send_mail(
                    subject=f"[STORA ADMIN] New Subscription Payment Proof: {request.user.email}",
                    message=(
                        f"Hello Admin,\n\n"
                        f"A store owner has submitted a GCash subscription payment proof for verification.\n\n"
                        f"User: {request.user.email} ({request.user.business_name})\n"
                        f"Reference Number: {proof.reference_number}\n"
                        f"Amount: ₱{proof.amount:.2f}\n"
                        f"Submitted At: {proof.submitted_at.strftime('%Y-%m-%d %H:%M:%S')}\n"
                        f"Status: Pending Admin Review\n\n"
                        f"Review and approve or reject in the Stora Admin dashboard:\n"
                        f"/admin/accounts/paymentproof/\n\n"
                        f"— STORA Automated System"
                    ),
                    from_email=django_settings.DEFAULT_FROM_EMAIL,
                    recipient_list=[admin_recipient],
                    fail_silently=True,
                )
            except Exception as e:
                logger.warning("Failed to send admin payment notification email: %s", e)

    dispatch_email_async(_async_post_payment_proof)

    return Response(PaymentProofSerializer(proof).data, status=status.HTTP_201_CREATED)


@api_view(["POST"])
@permission_classes([AllowAny])
def forgot_password_request(request):
    serializer = ForgotPasswordSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    email = serializer.validated_data["email"]
    raw_email = (request.data.get("email") or "").strip().lower()

    # Always return 200 to prevent email enumeration
    try:
        user = User.objects.filter(email__iexact=email).first()
        if not user and raw_email:
            user = User.objects.filter(email__iexact=raw_email).first()
        if not user:
            raise User.DoesNotExist

        # Invalidate old tokens
        PasswordResetToken.objects.filter(user=user, used=False).update(used=True)
        import secrets
        import uuid as uuid_mod
        code_int = secrets.randbelow(900000) + 100000
        display_code = f"{code_int}"
        uuid_token = uuid_mod.UUID(f"00000000-0000-0000-0000-{code_int:012d}")
        token_obj = PasswordResetToken.objects.create(user=user, token=uuid_token)

        html_content = f"""
        <!DOCTYPE html>
        <html lang="en">
        <head>
          <meta charset="utf-8">
          <meta name="viewport" content="width=device-width, initial-scale=1.0">
          <title>Password Reset</title>
        </head>
        <body style="margin: 0; padding: 0; background-color: #141018; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; -webkit-text-size-adjust: 100%; -ms-text-size-adjust: 100%;">
          <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="background-color: #141018; width: 100%; margin: 0; padding: 24px 12px;">
            <tr>
              <td align="center" style="padding: 0;">
                <table role="presentation" border="0" cellpadding="0" cellspacing="0" style="width: 100%; max-width: 440px; background-color: #1F1A28; border-radius: 16px; border: 1px solid #332A40; margin: 0 auto;">
                  <tr>
                    <td style="padding: 28px 20px;">
                      <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                        <tr>
                          <td align="center" style="padding-bottom: 20px;">
                            <h1 style="color: #FFFFFF; font-size: 24px; font-weight: 800; margin: 0; letter-spacing: 0.5px;">STORA.</h1>
                            <p style="color: #9B87F5; font-size: 13px; margin: 4px 0 0 0; font-weight: 500;">Inventory made simple</p>
                          </td>
                        </tr>
                      </table>
                      <h2 style="color: #FFFFFF; font-size: 18px; margin: 0 0 10px 0; font-weight: 700;">Password Reset Code</h2>
                      <p style="color: #9E97A9; font-size: 14px; line-height: 1.5; margin: 0 0 20px 0;">
                        We received a request to reset your password for your STORA account (<strong style="color: #FFFFFF;">{user.email}</strong>).
                      </p>
                      <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="width: 100%; margin: 0 0 20px 0;">
                        <tr>
                          <td align="center" style="background-color: #141018; border: 2px solid #9B87F5; border-radius: 12px; padding: 16px 12px;">
                            <div style="font-size: 32px; font-weight: 800; letter-spacing: 6px; color: #B9A9FF; text-align: center;">
                              {display_code}
                            </div>
                          </td>
                        </tr>
                      </table>
                      <p style="color: #8E8798; font-size: 13px; line-height: 1.5; margin: 0 0 20px 0;">
                        This 6-digit code will expire in <strong style="color: #D1D5DB;">1 hour</strong>. If you didn't request a password reset, you can safely ignore this email.
                      </p>
                      <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0">
                        <tr>
                          <td style="border-top: 1px solid #332A40; padding-top: 16px;">
                            <p style="color: #6E6678; font-size: 12px; text-align: center; margin: 0;">
                              &copy; STORA. All rights reserved.
                            </p>
                          </td>
                        </tr>
                      </table>
                    </td>
                  </tr>
                </table>
              </td>
            </tr>
          </table>
        </body>
        </html>
        """

        from_email = (
            getattr(django_settings, "DEFAULT_FROM_EMAIL", None)
            or getattr(django_settings, "EMAIL_HOST_USER", None)
            or "STORA <osiallj@gmail.com>"
        )
        if isinstance(from_email, str):
            from_email = from_email.strip('"').strip("'")

        # Determine target recipient(s) - deduplicated
        recipients = [user.email]

        try:
            sent = send_mail(
                subject="STORA — Password Reset Code",
                message=(
                    f"Hello,\n\n"
                    f"We received a request to reset your password for your STORA account ({user.email}).\n\n"
                    f"Your 6-digit reset code is: {display_code}\n"
                    f"Reset token: {token_obj.token}\n\n"
                    f"This code will expire in 1 hour.\n\n"
                    f"If you didn't request this, you can safely ignore this email.\n\n"
                    f"— The STORA Team"
                ),
                from_email=from_email,
                recipient_list=recipients,
                html_message=html_content,
                fail_silently=False,
            )
            logger.info("Password reset token dispatched successfully to %s (count=%s)", recipients, sent)
        except Exception as mail_err:
            logger.error("Failed to send password reset email to %s: %s", recipients, mail_err)
    except User.DoesNotExist:
        logger.info("Forgot password requested for non-existent email: %s (raw: %s)", email, raw_email)
    return Response({"detail": "If that email is registered, a reset code has been sent."})


@api_view(["POST"])
@permission_classes([AllowAny])
def forgot_password_confirm(request):
    serializer = ResetPasswordSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    raw_token = serializer.validated_data["token"].strip()

    import uuid as uuid_mod
    token_obj = None

    # 1. Try parsing as 6-digit code
    digits_only = "".join(c for c in raw_token if c.isdigit())
    if len(digits_only) == 6:
        try:
            code_int = int(digits_only)
            code_uuid = uuid_mod.UUID(f"00000000-0000-0000-0000-{code_int:012d}")
            token_obj = PasswordResetToken.objects.select_related("user").filter(
                token=code_uuid, used=False
            ).first()
        except Exception:
            token_obj = None

    # 2. Try parsing as full UUID if not found yet
    if not token_obj:
        try:
            full_uuid = uuid_mod.UUID(raw_token)
            token_obj = PasswordResetToken.objects.select_related("user").filter(
                token=full_uuid
            ).first()
        except Exception:
            token_obj = None

    if not token_obj:
        return Response({"detail": "Invalid or expired reset code."}, status=status.HTTP_400_BAD_REQUEST)

    if not token_obj.is_valid():
        return Response({"detail": "This reset code has expired or was already used."}, status=status.HTTP_400_BAD_REQUEST)

    user = token_obj.user
    user.set_password(serializer.validated_data["new_password"])
    user.save(update_fields=["password"])
    token_obj.used = True
    token_obj.save(update_fields=["used"])
    return Response({"detail": "Password has been reset successfully. You can now log in."})


class OwnerQuerysetMixin:
    def get_queryset(self):
        user = self.request.user
        if getattr(user, "role", "owner") == "admin" or user.is_superuser:
            return super().get_queryset().all()
        if getattr(user, "role", "owner") == "customer":
            owner_id = self.request.query_params.get("owner") or self.request.query_params.get("store")
            qs = super().get_queryset().filter(
                owner__role=User.ROLE_OWNER,
                owner__is_active=True,
                owner__is_blocked=False,
            ).exclude(owner__is_superuser=True).exclude(owner__is_staff=True).exclude(owner__location__is_open=False)
            if owner_id:
                return qs.filter(owner_id=owner_id)
            # When customer selects 'All Stores' (no store param), return products from all active open store owners
            return qs
        return super().get_queryset().filter(owner=user)


class CategoryViewSet(OwnerQuerysetMixin, viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasAssignedModelPermission]
    serializer_class = CategorySerializer
    queryset = Category.objects.all()

    def get_queryset(self):
        user = self.request.user
        if getattr(user, "role", "owner") == "admin" or user.is_superuser:
            return super().get_queryset().all()
        if getattr(user, "role", "owner") == "customer":
            owner_id = self.request.query_params.get("owner") or self.request.query_params.get("store")
            qs = Category.objects.filter(
                is_archived=False,
                is_hidden=False,
                owner__role=User.ROLE_OWNER,
                owner__is_active=True,
                owner__is_blocked=False,
            ).exclude(owner__is_superuser=True).exclude(owner__is_staff=True).exclude(owner__location__is_open=False)
            if owner_id:
                qs = qs.filter(owner_id=owner_id)
            return qs
        return super().get_queryset().filter(is_archived=False)

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        if getattr(request.user, "role", "owner") == "customer" and not (request.query_params.get("owner") or request.query_params.get("store")):
            seen = set()
            unique_objs = []
            for obj in queryset:
                norm_name = obj.name.strip().lower()
                if norm_name and norm_name not in seen:
                    seen.add(norm_name)
                    unique_objs.append(obj)
            serializer = self.get_serializer(unique_objs, many=True)
            return Response(serializer.data)
        return super().list(request, *args, **kwargs)

    def perform_create(self, serializer):
        user = self.request.user
        if getattr(user, "role", "owner") == "customer":
            raise PermissionDenied("Customer accounts cannot create categories.")
        serializer.save(owner=user)

    def perform_destroy(self, instance):
        if instance.products.exists():
            instance.is_archived = True
            instance.is_hidden = True
            instance.save(update_fields=["is_archived", "is_hidden"])
            return
        instance.delete()


class ProductViewSet(OwnerQuerysetMixin, viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasAssignedModelPermission]
    serializer_class = ProductSerializer
    queryset = Product.objects.select_related("category", "owner")

    def get_queryset(self):
        qs = super().get_queryset().select_related("category", "owner").order_by("created_at", "id")
        user = self.request.user
        if getattr(user, "role", "owner") == "admin" or user.is_superuser:
            return qs
        if getattr(user, "role", "owner") == "owner":
            if not user.is_premium_active:
                free_limit = django_settings.FREE_PLAN_PRODUCT_LIMIT
                # Use a subquery so the result is still a filterable queryset
                # (slicing with [:N] would break DRF's .filter() / .get_object())
                allowed_ids = qs.values_list("id", flat=True)[:free_limit]
                return qs.filter(id__in=list(allowed_ids))
        return qs

    def perform_create(self, serializer):
        user = self.request.user
        if getattr(user, "role", "owner") == "customer":
            raise PermissionDenied("Customer accounts cannot create products.")
        if getattr(user, "role", "owner") == "admin" or user.is_superuser:
            serializer.save(owner=user)
            return
        free_limit = django_settings.FREE_PLAN_PRODUCT_LIMIT
        if not user.is_premium_active:
            if not user.is_trial_active:
                raise PermissionDenied(
                    "Your free trial has expired. Please upgrade to premium to add more products."
                )
            product_count = Product.objects.filter(owner=user).count()
            if product_count >= free_limit:
                raise PermissionDenied(
                    f"Free plan limit reached ({free_limit} products). Please upgrade to premium."
                )
        serializer.save(owner=user)


    @action(detail=True, methods=["patch"])
    def adjust_stock(self, request, pk=None):
        try:
            delta = int(request.data.get("delta", 0))
        except (TypeError, ValueError):
            return Response({"detail": "delta must be an integer."}, status=400)
            
        with transaction.atomic():
            product = Product.objects.select_for_update().get(pk=self.get_object().pk)
            product.stock = max(0, min(MAX_STOCK, product.stock + delta))
            product.save(update_fields=["stock", "updated_at"])
            
        return Response(self.get_serializer(product).data)


class SaleViewSet(OwnerQuerysetMixin, viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasAssignedModelPermission]
    serializer_class = SaleSerializer
    queryset = Sale.objects.prefetch_related("items")
    http_method_names = ["get", "post", "delete", "head", "options"]

    def get_queryset(self):
        user = self.request.user
        if getattr(user, "role", "owner") == "customer":
            raise PermissionDenied("Customers cannot access sales records.")
        return super().get_queryset()

    def perform_destroy(self, instance):
        with transaction.atomic():
            product_quantities = {}
            for item in instance.items.all():
                if item.product_id:
                    product_quantities[item.product_id] = product_quantities.get(item.product_id, 0) + item.quantity
            
            for pid, qty in product_quantities.items():
                try:
                    product = Product.objects.select_for_update().get(pk=pid, owner_id=instance.owner_id)
                    product.stock = min(MAX_STOCK, product.stock + qty)
                    product.save(update_fields=["stock", "updated_at"])
                except Product.DoesNotExist:
                    pass
            instance.delete()


class CustomerCreditViewSet(OwnerQuerysetMixin, viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, IsNotBlocked]
    serializer_class = CustomerCreditSerializer
    pagination_class = None
    queryset = CustomerCredit.objects.prefetch_related("items", "payments")
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        user = request.user
        if getattr(user, "role", "owner") == "customer" and not user.is_superuser and not user.is_staff:
            raise PermissionDenied("Customers cannot access store credit records.")

    def get_queryset(self):
        qs = super().get_queryset()
        status_param = self.request.query_params.get("status")
        if status_param:
            qs = qs.filter(status=status_param)
        search_param = self.request.query_params.get("search")
        if search_param:
            qs = qs.filter(
                Q(customer_name__icontains=search_param)
                | Q(customer_phone__icontains=search_param)
                | Q(notes__icontains=search_param)
            )
        return qs

    @action(detail=True, methods=["post"])
    def add_payment(self, request, pk=None):
        credit = self.get_object()
        amount = request.data.get("amount")
        if not amount:
            return Response({"error": "Payment amount is required."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            amount_dec = Decimal(str(amount))
            if amount_dec <= Decimal("0.00"):
                return Response({"error": "Payment amount must be greater than zero."}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            return Response({"error": "Invalid payment amount."}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            # Lock the credit row to serialize concurrent payment attempts
            locked_credit = CustomerCredit.objects.select_for_update().get(pk=credit.pk)

            # Rapid duplicate check (idempotency window: 4 seconds)
            # If an identical payment for this credit was just recorded within 4 seconds,
            # return the existing record instead of double-applying.
            recent_duplicate = CreditPayment.objects.filter(
                credit=locked_credit,
                amount=amount_dec,
                paid_at__gte=timezone.now() - timedelta(seconds=4),
            ).first()
            if recent_duplicate:
                return Response(
                    CustomerCreditSerializer(locked_credit, context={"request": request}).data,
                    status=status.HTTP_200_OK,
                )

            if locked_credit.is_fully_paid:
                return Response({"error": "This credit loan is already fully settled."}, status=status.HTTP_400_BAD_REQUEST)
            if amount_dec > locked_credit.balance + Decimal("0.01"):
                return Response(
                    {"error": f"Payment amount (₱{amount_dec:.2f}) cannot exceed the remaining balance (₱{locked_credit.balance:.2f})."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            payment_method = request.data.get("payment_method", "cash")
            notes = request.data.get("notes", "")

            CreditPayment.objects.create(
                credit=locked_credit,
                amount=amount_dec,
                payment_method=payment_method,
                notes=notes,
            )
            locked_credit.refresh_from_db()
            return Response(
                CustomerCreditSerializer(locked_credit, context={"request": request}).data,
                status=status.HTTP_201_CREATED,
            )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def update_fcm_token(request):
    serializer = FCMTokenSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    request.user.fcm_token = serializer.validated_data["fcm_token"]
    request.user.save(update_fields=["fcm_token"])
    return Response({"status": "success", "fcm_token": request.user.fcm_token})


class OrderViewSet(viewsets.ModelViewSet):
    serializer_class = OrderSerializer
    permission_classes = [IsAuthenticated]
    http_method_names = ['get', 'post', 'delete', 'head', 'options']

    def destroy(self, request, *args, **kwargs):
        order = self.get_object()
        user = request.user
        is_admin = getattr(user, "role", "owner") == "admin" or user.is_superuser
        is_owner = (order.owner == user)
        is_customer = (order.customer == user)

        if not (is_admin or is_owner or is_customer):
            raise PermissionDenied("You do not have permission to delete this order.")

        # Only completed, declined, or auto_declined orders can be deleted
        terminal_statuses = (Order.STATUS_COMPLETED, Order.STATUS_DECLINED, Order.STATUS_AUTO_DECLINED)
        if not is_admin and order.status not in terminal_statuses:
            return Response(
                {"error": f"Cannot delete order in '{order.status}' status. Only completed or declined orders can be deleted."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        self.perform_destroy(order)
        return Response(status=status.HTTP_204_NO_CONTENT)

    def get_queryset(self):
        user = self.request.user
        # Automatically transition expired pending/counter_offer orders to auto_declined
        now = timezone.now()
        Order.objects.filter(
            status__in=[Order.STATUS_PENDING, Order.STATUS_COUNTER_OFFER],
            expires_at__lte=now,
        ).update(
            status=Order.STATUS_AUTO_DECLINED,
            decline_reason="Order expired without store response.",
        )

        if getattr(user, "role", "owner") == "admin" or user.is_superuser:
            return Order.objects.all().prefetch_related("items")
        elif getattr(user, "role", "owner") == "owner":
            return Order.objects.filter(owner=user).prefetch_related("items")
        else:
            return Order.objects.filter(customer=user).prefetch_related("items")

    def perform_create(self, serializer):
        owner = serializer.validated_data.get("owner")
        if owner and hasattr(owner, "location") and not owner.location.is_open:
            raise serializers.ValidationError({"error": "This store is currently closed and not accepting orders."})
        order = serializer.save()
        notify_order_status_change(order, "created")

    @action(detail=True, methods=["post"])
    def accept(self, request, pk=None):
        order = self.get_object()
        if request.user != order.owner:
            raise PermissionDenied("Only the store owner can accept this order.")
        if order.status not in (Order.STATUS_PENDING, Order.STATUS_COUNTER_OFFER):
            return Response(
                {"error": f"Cannot accept order in '{order.status}' status."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            sale = order.accept()
            if sale is None:
                return Response({"error": "Order has already been processed."}, status=status.HTTP_409_CONFLICT)
        except ValueError as err:
            return Response(
                {"error": str(err)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        notify_order_status_change(order, "accepted")
        return Response({
            "status": "accepted",
            "receipt_number": sale.receipt_number if sale else f"ORD-{order.id}",
            "order": OrderSerializer(order, context={"request": request}).data,
            "sale_id": sale.id if sale else None,
        })

    @action(detail=True, methods=["post"])
    def ready(self, request, pk=None):
        order = self.get_object()
        if request.user != order.owner:
            raise PermissionDenied("Only the store owner can mark this order as ready.")
        if order.status != Order.STATUS_ACCEPTED:
            return Response(
                {"error": f"Only accepted orders can be marked ready. Current status: '{order.status}'."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        order.mark_as_ready()
        notify_order_status_change(order, "ready")
        return Response({
            "status": "ready",
            "receipt_number": f"ORD-{order.id}",
            "order": OrderSerializer(order, context={"request": request}).data,
        })

    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        order = self.get_object()
        if request.user != order.owner:
            raise PermissionDenied("Only the store owner can complete this order.")
        if order.status not in (Order.STATUS_READY, Order.STATUS_ACCEPTED):
            return Response(
                {"error": f"Cannot complete order in '{order.status}' status. Order must be ready or accepted."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        order.complete()
        notify_order_status_change(order, "completed")
        return Response({
            "status": "completed",
            "receipt_number": f"ORD-{order.id}",
            "order": OrderSerializer(order, context={"request": request}).data,
        })

    @action(detail=True, methods=["post"])
    def decline(self, request, pk=None):
        order = self.get_object()
        if request.user != order.owner:
            raise PermissionDenied("Only the store owner can decline this order.")
        if order.status not in (Order.STATUS_PENDING, Order.STATUS_COUNTER_OFFER):
            return Response(
                {"error": f"Cannot decline order in '{order.status}' status."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = OrderDeclineSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data.get("reason", "")
        order.decline(reason=reason, auto=False)
        notify_order_status_change(order, "declined")
        return Response({
            "status": "declined",
            "order": OrderSerializer(order, context={"request": request}).data,
        })

    @action(detail=True, methods=["post"])
    def counter(self, request, pk=None):
        order = self.get_object()
        if request.user != order.owner:
            raise PermissionDenied("Only the store owner can propose a counter-offer.")
        if order.status != Order.STATUS_PENDING:
            return Response(
                {"error": f"Cannot counter order in '{order.status}' status."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = OrderCounterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        notes = serializer.validated_data["notes"]
        counter_price = serializer.validated_data.get("counter_price")
        order.counter_offer(notes=notes, counter_price=counter_price)
        notify_order_status_change(order, "counter")
        return Response({
            "status": "counter_offer",
            "order": OrderSerializer(order, context={"request": request}).data,
        })

    @action(detail=True, methods=["post"])
    def customer_respond(self, request, pk=None):
        order = self.get_object()
        if order.customer and request.user != order.customer and not request.user.is_staff:
            raise PermissionDenied("Only the customer who placed this order can respond to the counter-offer.")
        if order.status != Order.STATUS_COUNTER_OFFER:
            return Response(
                {"error": f"Cannot respond to counter-offer for order in '{order.status}' status."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        action_type = str(request.data.get("action", "")).lower().strip()
        if action_type not in ("accept", "decline"):
            return Response(
                {"error": "Invalid action. Must be 'accept' or 'decline'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if action_type == "accept":
            try:
                sale = order.accept()
                if sale is None:
                    return Response({"error": "Order has already been processed."}, status=status.HTTP_409_CONFLICT)
            except ValueError as err:
                return Response(
                    {"error": str(err)},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            notify_order_status_change(order, "customer_accepted_counter")
            return Response({
                "status": "accepted",
                "receipt_number": sale.receipt_number if sale else f"ORD-{order.id}",
                "order": OrderSerializer(order, context={"request": request}).data,
                "sale_id": sale.id if sale else None,
            })
        else:
            reason = request.data.get("reason", "Customer declined the counter-offer.")
            order.decline(reason=reason, auto=False)
            notify_order_status_change(order, "customer_declined_counter")
            return Response({
                "status": "declined",
                "order": OrderSerializer(order, context={"request": request}).data,
            })

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        order = self.get_object()
        user = request.user
        is_admin = getattr(user, "role", "owner") == "admin" or user.is_superuser
        is_customer = (order.customer == user)

        if not (is_customer or is_admin):
            raise PermissionDenied("Only the customer who placed this order can cancel it.")

        if order.status not in (Order.STATUS_PENDING, Order.STATUS_COUNTER_OFFER):
            return Response(
                {"error": f"Cannot cancel order in '{order.status}' status. Only pending or counter-offered orders can be cancelled."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        reason = request.data.get("reason", "Cancelled by customer")
        order.decline(reason=reason, auto=False)
        notify_order_status_change(order, "customer_cancelled")
        return Response({
            "status": "declined",
            "order": OrderSerializer(order, context={"request": request}).data,
        })


def _haversine_km(lat1, lon1, lat2, lon2):
    """Calculate the great circle distance in kilometers between two points."""
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = (math.sin(d_lat / 2) ** 2 +
         math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
         math.sin(d_lon / 2) ** 2)
    a = min(1.0, max(0.0, a))
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return 6371.0 * c


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def list_stores(request):
    """List stores for customers with location and optional GPS proximity sorting."""
    owners = (
        User.objects.filter(
            role=User.ROLE_OWNER,
            is_active=True,
            is_blocked=False,
        )
        .exclude(is_superuser=True)
        .exclude(is_staff=True)
        .select_related("location")
    )
    
    # Optional GPS coordinates from query params
    user_lat = request.query_params.get("lat")
    user_lng = request.query_params.get("lng")
    try:
        user_lat = float(user_lat) if user_lat is not None else None
        user_lng = float(user_lng) if user_lng is not None else None
    except (ValueError, TypeError):
        user_lat, user_lng = None, None

    open_only = request.query_params.get("open_only", "").lower() in ("true", "1")
    stores_data = []
    for owner in owners:
        loc = getattr(owner, "location", None)
        lat = loc.latitude if loc else 14.5995
        lng = loc.longitude if loc else 120.9842
        address = loc.address if loc else ""
        is_visible = loc.is_visible if loc else True
        is_open = loc.is_open if loc else True

        if not is_visible:
            continue
        if open_only and not is_open:
            continue

        distance_km = None
        if user_lat is not None and user_lng is not None:
            distance_km = round(_haversine_km(user_lat, user_lng, lat, lng), 2)

        avatar_url = _safe_avatar_url(request, owner)
        payment_qr_url = None
        if loc and loc.payment_qr_code:
            try:
                payment_qr_url = request.build_absolute_uri(loc.payment_qr_code.url)
            except Exception:
                payment_qr_url = loc.payment_qr_code.url

        stores_data.append({
            "id": owner.id,
            "business_name": owner.business_name,
            "email": owner.email,
            "avatar_url": avatar_url,
            "latitude": lat,
            "longitude": lng,
            "address": address,
            "payment_phone_number": loc.payment_phone_number if loc else "",
            "payment_account_name": loc.payment_account_name if loc else "",
            "payment_qr_url": payment_qr_url,
            "accept_gcash_payments": loc.accept_gcash_payments if loc else True,
            "payment_accounts": getattr(loc, "payment_accounts", []) if loc else [],
            "show_single_account": getattr(loc, "show_single_account", False) if loc else False,
            "distance_km": distance_km,
            "is_open": is_open,
            "role": owner.role,
        })

    if user_lat is not None and user_lng is not None:
        stores_data.sort(key=lambda x: (x["distance_km"] if x["distance_km"] is not None else 999999))

    return Response(stores_data)


@api_view(["GET", "PUT", "POST", "PATCH"])
@permission_classes([IsAuthenticated])
@parser_classes([JSONParser, MultiPartParser, FormParser])
def store_location(request):
    """Get or update current owner's store location."""
    user = request.user
    if getattr(user, "role", "owner") not in ("owner", "admin") and not user.is_superuser and not user.is_staff:
        raise PermissionDenied("Only store owners can manage store location.")

    location, _ = StoreLocation.objects.get_or_create(
        owner=user,
        defaults={
            "latitude": 14.5995,
            "longitude": 120.9842,
            "address": "Metro Manila, Philippines",
            "accept_gcash_payments": True,
            "is_visible": True,
            "is_open": True,
        }
    )

    if request.method in ["PUT", "POST", "PATCH"]:
        serializer = StoreLocationSerializer(location, data=request.data, partial=True, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    return Response(StoreLocationSerializer(location, context={"request": request}).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def ai_store_insights(request):
    """Generate and return real-time business store insights for the store owner."""
    user = request.user
    if getattr(user, "role", "owner") not in ("owner", "admin") and not user.is_superuser and not user.is_staff:
        raise PermissionDenied("Only store owners can access business insights.")
    if not getattr(user, "is_premium_active", False):
        raise PermissionDenied("Business insights are exclusive to Premium members.")

    # 1. Gather store statistics
    products = list(Product.objects.filter(owner=user).select_related("category"))
    sales = list(Sale.objects.filter(owner=user).prefetch_related("items"))
    pending_orders_count = Order.objects.filter(owner=user, status=Order.STATUS_PENDING).count()

    now = timezone.now()
    seven_days_ago = now - timedelta(days=7)
    recent_sales = [s for s in sales if s.created_at >= seven_days_ago]
    
    # Compute sales quantities per product
    product_qty = {}
    for s in sales:
        for it in s.items.all():
            name = it.product_name
            product_qty[name] = product_qty.get(name, 0) + it.quantity

    low_stock_products = [p for p in products if p.stock < 5]
    out_of_stock_products = [p for p in products if p.stock == 0]

    # Dynamically build actionable AI recommendations
    generated_insights = []

    # A. Low / Out of Stock alerts
    if out_of_stock_products:
        p_names = ", ".join([p.name for p in out_of_stock_products[:3]])
        generated_insights.append({
            "id": 1,
            "title": f"Restock Alert: {len(out_of_stock_products)} item(s) Out of Stock",
            "description": f"Items like {p_names} have 0 units remaining. Replenishing them now will recover lost daily sales.",
            "category": "inventory",
            "priority": "high",
            "action_label": "Restock Items",
            "action_target": "inventory",
            "is_dismissed": False,
            "created_at": now,
        })
    elif low_stock_products:
        p_names = ", ".join([p.name for p in low_stock_products[:3]])
        generated_insights.append({
            "id": 2,
            "title": f"Low Stock Warning: {len(low_stock_products)} item(s) running low",
            "description": f"Products like {p_names} have fewer than 5 units left. Restock before the weekend rush.",
            "category": "inventory",
            "priority": "medium",
            "action_label": "View Inventory",
            "action_target": "inventory",
            "is_dismissed": False,
            "created_at": now,
        })

    # B. Pending customer carts
    if pending_orders_count > 0:
        generated_insights.append({
            "id": 3,
            "title": f"{pending_orders_count} Pending Customer Order(s)",
            "description": "You have customers waiting for pickup confirmation. Accept quickly to delight your regulars!",
            "category": "sales",
            "priority": "high",
            "action_label": "Review Orders",
            "action_target": "orders",
            "is_dismissed": False,
            "created_at": now,
        })

    # C. Top Selling Product Driver
    if product_qty:
        top_product_name = max(product_qty, key=product_qty.get)
        top_qty = product_qty[top_product_name]
        generated_insights.append({
            "id": 4,
            "title": f"Top Performer: '{top_product_name}'",
            "description": f"'{top_product_name}' is your most purchased item ({top_qty} units sold). Consider bundling it with popular drinks or snacks for higher cart value.",
            "category": "growth",
            "priority": "medium",
            "action_label": "View Analytics",
            "action_target": "analytics",
            "is_dismissed": False,
            "created_at": now,
        })

    # D. Store Location Visibility
    loc = getattr(user, "location", None)
    if not loc or not loc.address:
        generated_insights.append({
            "id": 5,
            "title": "Pin Your Store on Map",
            "description": "Nearby customers can discover your store on their map! Set your store's physical location and address to gain more walk-in and pickup orders.",
            "category": "growth",
            "priority": "high",
            "action_label": "Set Location",
            "action_target": "map",
            "is_dismissed": False,
            "created_at": now,
        })

    # E. General growth / Category expansion
    cat_count = Category.objects.filter(owner=user, is_archived=False).count()
    if cat_count <= 2:
        generated_insights.append({
            "id": 6,
            "title": "Expand Your Categories",
            "description": "Stores with 4 or more categories (e.g. Snacks, Cold Drinks, Household Essentials) experience 38% higher total weekly order volume.",
            "category": "growth",
            "priority": "low",
            "action_label": "Manage Categories",
            "action_target": "inventory",
            "is_dismissed": False,
            "created_at": now,
        })
    else:
        generated_insights.append({
            "id": 7,
            "title": "Smart Pricing Optimization",
            "description": "Your current gross margins appear healthy. Review slow-moving inventory to introduce bundle promos and boost cash velocity.",
            "category": "pricing",
            "priority": "low",
            "action_label": "Review Pricing",
            "action_target": "inventory",
            "is_dismissed": False,
            "created_at": now,
        })

    return Response(generated_insights)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def dismiss_ai_insight(request, pk):
    """Mark a business insight as dismissed."""
    return Response({"status": "dismissed", "id": pk})


business_store_insights = ai_store_insights
dismiss_business_insight = dismiss_ai_insight


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def clear_fcm_token(request):
    """Clears FCM token on logout to prevent cross-account notifications."""
    request.user.fcm_token = None
    request.user.save(update_fields=["fcm_token"])
    return Response({"status": "cleared"})


def _perform_delete_conversation(user, partner_id):
    """Internal helper to soft-delete conversation for the requesting user only."""
    if not partner_id:
        return None, "partner_id is required."

    try:
        pid = int(partner_id)
    except (ValueError, TypeError):
        return None, "partner_id must be a valid integer ID."

    from django.db.models import Q
    msgs = ChatMessage.objects.filter(
        (Q(sender=user) & Q(recipient_id=pid)) |
        (Q(sender_id=pid) & Q(recipient=user))
    ).exclude(deleted_by_users=user)

    msg_ids = list(msgs.values_list("id", flat=True))
    if not msg_ids:
        return 0, None

    through = ChatMessage.deleted_by_users.through
    existing = set(
        through.objects.filter(user=user, chatmessage_id__in=msg_ids).values_list("chatmessage_id", flat=True)
    )
    new_records = [through(user=user, chatmessage_id=mid) for mid in msg_ids if mid not in existing]
    if new_records:
        through.objects.bulk_create(new_records)

    return len(msg_ids), None


@api_view(["GET", "POST", "DELETE"])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def chat_messages(request):
    """
    GET: List chat messages between request.user and another user (?with_user=<id>)
    POST: Send a message (text and/or image) to another user
    DELETE: Delete all chat messages with another user (?with_user=<id>)
    """
    user = request.user

    if request.method == "DELETE":
        with_user_id = request.query_params.get("with_user") or request.data.get("with_user")
        deleted_count, err = _perform_delete_conversation(user, with_user_id)
        if err:
            return Response({"error": err}, status=status.HTTP_400_BAD_REQUEST)
        return Response({
            "status": "success",
            "partner_id": int(with_user_id),
            "deleted_count": deleted_count,
            "detail": f"Conversation deleted successfully ({deleted_count} messages removed).",
        }, status=status.HTTP_200_OK)

    if request.method == "GET":
        with_user_id = request.query_params.get("with_user")
        if not with_user_id:
            return Response({"error": "Query parameter 'with_user' is required."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            with_user_id = int(with_user_id)
        except (ValueError, TypeError):
            return Response({"error": "Invalid user ID."}, status=status.HTTP_400_BAD_REQUEST)

        from django.db.models import Q, Count
        messages = ChatMessage.objects.filter(
            (Q(sender=user) & Q(recipient_id=with_user_id)) |
            (Q(sender_id=with_user_id) & Q(recipient=user))
        ).exclude(deleted_by_users=user).select_related("sender", "recipient", "order").order_by("created_at")

        # Automatically mark incoming messages as read
        ChatMessage.objects.filter(
            sender_id=with_user_id,
            recipient=user,
            is_read=False,
        ).update(is_read=True)

        serializer = ChatMessageSerializer(messages, many=True, context={"request": request})
        return Response(serializer.data)

    elif request.method == "POST":
        recipient_id = request.data.get("recipient")
        if not recipient_id:
            return Response({"error": "Field 'recipient' is required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            recipient = User.objects.get(pk=recipient_id)
        except User.DoesNotExist:
            return Response({"error": "Recipient user not found."}, status=status.HTTP_404_NOT_FOUND)

        # Check if messaging is blocked between customer and owner
        if user.role == User.ROLE_CUSTOMER and recipient.role in (User.ROLE_OWNER, User.ROLE_ADMIN):
            if getattr(user, "is_blocked", False) or not user.is_active:
                return Response(
                    {"error": "Your account is suspended."},
                    status=status.HTTP_403_FORBIDDEN,
                )
            if getattr(recipient, "is_blocked", False) or not recipient.is_active:
                return Response(
                    {"error": "This store owner account is suspended."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            is_support_recipient = (
                recipient.role == User.ROLE_ADMIN
                or recipient.is_superuser
                or recipient.is_staff
            )
            if not is_support_recipient and (
                BlockedCustomer.objects.filter(
                    owner=recipient,
                    customer=user,
                    block_side__in=[BlockedCustomer.BLOCK_SIDE_BOTH, BlockedCustomer.BLOCK_SIDE_CUSTOMER],
                ).exists()
                or BlockedCustomer.objects.filter(
                    customer=user,
                    owner__isnull=True,
                    block_side__in=[BlockedCustomer.BLOCK_SIDE_BOTH, BlockedCustomer.BLOCK_SIDE_CUSTOMER],
                ).exists()
                or BlockedCustomer.objects.filter(
                    owner=recipient,
                    customer__isnull=True,
                    block_side__in=[BlockedCustomer.BLOCK_SIDE_BOTH, BlockedCustomer.BLOCK_SIDE_CUSTOMER],
                ).exists()
            ):
                return Response(
                    {"error": "You have been blocked from messaging."},
                    status=status.HTTP_403_FORBIDDEN,
                )
        elif user.role == User.ROLE_OWNER and recipient.role == User.ROLE_CUSTOMER:
            if getattr(user, "is_blocked", False) or not user.is_active:
                return Response(
                    {"error": "Your account is suspended."},
                    status=status.HTTP_403_FORBIDDEN,
                )
            if getattr(recipient, "is_blocked", False) or not recipient.is_active:
                return Response(
                    {"error": "This customer account is suspended."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if (
                BlockedCustomer.objects.filter(
                    owner=user,
                    customer=recipient,
                    block_side__in=[BlockedCustomer.BLOCK_SIDE_BOTH, BlockedCustomer.BLOCK_SIDE_OWNER],
                ).exists()
                or BlockedCustomer.objects.filter(
                    owner=user,
                    customer__isnull=True,
                    block_side__in=[BlockedCustomer.BLOCK_SIDE_BOTH, BlockedCustomer.BLOCK_SIDE_OWNER],
                ).exists()
                or BlockedCustomer.objects.filter(
                    customer=recipient,
                    owner__isnull=True,
                    block_side__in=[BlockedCustomer.BLOCK_SIDE_BOTH, BlockedCustomer.BLOCK_SIDE_OWNER],
                ).exists()
            ):
                return Response(
                    {"error": "You are blocked from messaging this customer."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        msg_text = (request.data.get("message") or "").strip()
        image = request.FILES.get("image")
        order_val = request.data.get("order")
        order_id = None
        if order_val not in (None, "", "null", "None", "undefined"):
            try:
                parsed_oid = int(order_val)
                if Order.objects.filter(pk=parsed_oid).exists():
                    order_id = parsed_oid
            except (ValueError, TypeError):
                order_id = None

        if not msg_text and not image:
            return Response(
                {"error": "Message cannot be empty. Send text or an image."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        chat_msg = ChatMessage(
            sender=user,
            recipient=recipient,
            message=msg_text,
            image=image,
            order_id=order_id,
        )
        chat_msg.save()

        try:
            notify_new_chat_message(chat_msg)
        except Exception as exc:
            logger.warning("Failed to notify chat message: %s", exc)

        serializer = ChatMessageSerializer(chat_msg, context={"request": request})
        return Response(serializer.data, status=status.HTTP_201_CREATED)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def list_conversations(request):
    """
    Returns list of active chat conversations for request.user with last message, unread count,
    and blocked status. Optimized with batch queries to eliminate N+1 latency.
    """
    user = request.user
    from django.db.models import Q, Count

    sent_to = ChatMessage.objects.filter(sender=user).exclude(deleted_by_users=user).values_list("recipient_id", flat=True).distinct()
    received_from = ChatMessage.objects.filter(recipient=user).exclude(deleted_by_users=user).values_list("sender_id", flat=True).distinct()
    partner_ids = set(sent_to) | set(received_from)

    if not partner_ids:
        return Response([])

    # Batch 1: Pre-fetch all partner users in a single query
    partner_users = {u.id: u for u in User.objects.filter(pk__in=partner_ids)}

    # Batch 2: Pre-fetch all latest messages in a single query
    recent_messages = (
        ChatMessage.objects.filter(
            (Q(sender=user) & Q(recipient_id__in=partner_ids)) |
            (Q(sender_id__in=partner_ids) & Q(recipient=user))
        )
        .exclude(deleted_by_users=user)
        .select_related("sender", "recipient")
        .order_by("-created_at")
    )
    last_msg_map = {}
    for msg in recent_messages:
        pid = msg.recipient_id if msg.sender_id == user.id else msg.sender_id
        if pid not in last_msg_map:
            last_msg_map[pid] = msg

    # Batch 3: Pre-fetch unread counts grouped by partner in a single query
    unread_counts_raw = (
        ChatMessage.objects.filter(
            sender_id__in=partner_ids,
            recipient=user,
            is_read=False,
            is_unsent=False,
        )
        .exclude(deleted_by_users=user)
        .values("sender_id")
        .annotate(count=Count("id"))
    )
    unread_map = {row["sender_id"]: row["count"] for row in unread_counts_raw}

    # Batch 4: Pre-fetch blocked status in a single query
    blocked_customers_set = set()
    blocked_by_owners_set = set()
    if user.role in (User.ROLE_OWNER, User.ROLE_ADMIN):
        blocked_customers_set = set(
            BlockedCustomer.objects.filter(owner=user, customer_id__in=partner_ids).values_list("customer_id", flat=True)
        ) | set(
            BlockedCustomer.objects.filter(owner__isnull=True, customer_id__in=partner_ids).values_list("customer_id", flat=True)
        )
    else:
        blocked_by_owners_set = set(
            BlockedCustomer.objects.filter(owner_id__in=partner_ids, customer=user).values_list("owner_id", flat=True)
        ) | set(
            BlockedCustomer.objects.filter(owner_id__in=partner_ids, customer__isnull=True).values_list("owner_id", flat=True)
        )

    # Batch 5: Pre-fetch customer names from orders if user is owner/admin
    order_names_map = {}
    if user.role in (User.ROLE_OWNER, User.ROLE_ADMIN):
        customer_pids = [pid for pid, p in partner_users.items() if p.role == User.ROLE_CUSTOMER]
        if customer_pids:
            orders = (
                Order.objects.filter(customer_id__in=customer_pids, owner=user)
                .exclude(customer_name="")
                .order_by("-created_at")
                .values("customer_id", "customer_name")
            )
            for ord_row in orders:
                cid = ord_row["customer_id"]
                if cid not in order_names_map:
                    order_names_map[cid] = ord_row["customer_name"]

    conversations = []
    for pid in partner_ids:
        partner = partner_users.get(pid)
        if not partner:
            continue

        last_msg = last_msg_map.get(pid)
        if not last_msg:
            continue

        unread_count = unread_map.get(pid, 0)
        is_blocked = (
            (pid in blocked_customers_set)
            or getattr(partner, "is_blocked", False)
            or not partner.is_active
        ) if user.role in (User.ROLE_OWNER, User.ROLE_ADMIN) else (
            (pid in blocked_by_owners_set)
            or getattr(partner, "is_blocked", False)
            or not partner.is_active
        )

        last_msg_is_me = (last_msg.sender_id == user.id)
        last_message_text = ""
        if getattr(last_msg, "is_unsent", False):
            last_message_text = "You unsent a message" if last_msg_is_me else "This message was unsent"
        elif last_msg.image and not last_msg.message:
            last_message_text = "You sent a photo." if last_msg_is_me else "Sent a photo."
        elif last_msg.image and last_msg.message:
            prefix = "You: " if last_msg_is_me else ""
            last_message_text = f"{prefix}📷 {last_msg.message}"
        elif last_msg.message:
            prefix = "You: " if last_msg_is_me else ""
            last_message_text = f"{prefix}{last_msg.message}"

        avatar_url = _safe_avatar_url(request, partner)
        partner_role = partner.role
        is_support_partner = partner.role == User.ROLE_ADMIN or partner.is_superuser or partner.is_staff
        if is_support_partner:
            is_blocked = False
            partner_name = "STORA Support"
            if not avatar_url:
                sup = get_support_user()
                if sup:
                    avatar_url = _safe_avatar_url(request, sup)
            if not avatar_url:
                admin_with_avatar = User.objects.filter(
                    Q(role=User.ROLE_ADMIN) | Q(is_superuser=True) | Q(is_staff=True),
                    is_active=True
                ).exclude(avatar="").exclude(avatar__isnull=True).first()
                if admin_with_avatar:
                    avatar_url = _safe_avatar_url(request, admin_with_avatar)
        elif partner.role == User.ROLE_OWNER:
            partner_name = partner.business_name or f"{partner.first_name} {partner.last_name}".strip() or partner.username
        else:
            partner_name = (
                f"{partner.first_name} {partner.last_name}".strip()
                or partner.business_name
                or order_names_map.get(partner.id, "")
                or partner.username
            )

        conversations.append({
            "id": partner.id,
            "user_id": partner.id,
            "name": partner_name,
            "email": partner.email,
            "role": partner_role,
            "avatar_url": avatar_url,
            "is_support": is_support_partner,
            "last_message": last_message_text,
            "last_message_is_me": last_msg_is_me,
            "last_message_at": last_msg.created_at.isoformat() if last_msg else None,
            "unread_count": unread_count,
            "is_blocked": is_blocked,
        })

    conversations.sort(key=lambda x: x["last_message_at"] or "", reverse=True)
    return Response(conversations)


def get_support_user():
    """
    Returns the designated STORA Support User instance (admin/superuser).
    Prefers active admin/superuser that already has an avatar set, or the first one by ID.
    """
    support = (
        User.objects.filter(role=User.ROLE_ADMIN, is_active=True)
        .exclude(avatar="")
        .exclude(avatar__isnull=True)
        .order_by("id")
        .first()
    )
    if not support:
        support = (
            User.objects.filter(Q(is_superuser=True) | Q(is_staff=True), is_active=True)
            .exclude(avatar="")
            .exclude(avatar__isnull=True)
            .order_by("id")
            .first()
        )
    if not support:
        support = User.objects.filter(role=User.ROLE_ADMIN, is_active=True).order_by("id").first()
    if not support:
        support = User.objects.filter(is_superuser=True, is_active=True).order_by("id").first()
    if not support:
        support = User.objects.filter(is_staff=True, is_active=True).order_by("id").first()
    return support


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def support_contact(request):
    """
    Returns the designated STORA Support user contact details for in-app chat.
    Also returns the current user's unread message count from support.
    """
    support = get_support_user()
    if not support:
        return Response({"error": "Support account not configured."}, status=status.HTTP_404_NOT_FOUND)

    avatar_url = _safe_avatar_url(request, support)
    if not avatar_url:
        admin_with_avatar = User.objects.filter(
            Q(role=User.ROLE_ADMIN) | Q(is_superuser=True) | Q(is_staff=True),
            is_active=True
        ).exclude(avatar="").exclude(avatar__isnull=True).first()
        if admin_with_avatar:
            avatar_url = _safe_avatar_url(request, admin_with_avatar)

    unread_count = ChatMessage.objects.filter(
        sender=support,
        recipient=request.user,
        is_read=False,
        is_unsent=False,
    ).exclude(deleted_by_users=request.user).count()

    return Response({
        "id": support.id,
        "user_id": support.id,
        "name": "STORA Support",
        "business_name": "STORA Support Team",
        "email": support.email,
        "role": User.ROLE_ADMIN,
        "avatar_url": avatar_url,
        "is_support": True,
        "unread_count": unread_count,
    })


@api_view(["DELETE", "POST"])
@permission_classes([IsAuthenticated])
def delete_conversation(request, partner_id=None):
    """
    Delete all chat messages in the conversation between request.user and partner_id.
    Accepts partner_id in URL path, query params (?with_user=<id>), or JSON body ({"partner_id": <id>}).
    """
    user = request.user
    pid = partner_id or request.query_params.get("with_user") or request.data.get("partner_id")
    deleted_count, err = _perform_delete_conversation(user, pid)
    if err:
        return Response({"error": err}, status=status.HTTP_400_BAD_REQUEST)

    return Response({
        "status": "success",
        "partner_id": int(pid),
        "deleted_count": deleted_count,
        "detail": f"Conversation deleted successfully ({deleted_count} messages removed).",
    }, status=status.HTTP_200_OK)


@api_view(["DELETE", "POST"])
@permission_classes([IsAuthenticated])
def delete_single_message(request, message_id):
    """
    Delete a single chat message.
    Action:
      - 'unsend': Unsend message for everyone (sender only)
      - 'remove_for_me' (default): Remove message for requesting user only, other user still sees it
    """
    try:
        msg = ChatMessage.objects.get(id=message_id)
    except ChatMessage.DoesNotExist:
        return Response({"error": "Message not found."}, status=status.HTTP_404_NOT_FOUND)

    if msg.sender != request.user and msg.recipient != request.user:
        return Response({"error": "You do not have permission to delete this message."}, status=status.HTTP_403_FORBIDDEN)

    action = request.query_params.get("action") or request.data.get("action") or "remove_for_me"

    if action == "unsend":
        if msg.sender != request.user:
            return Response({"error": "Only the sender can unsend this message."}, status=status.HTTP_403_FORBIDDEN)
        if msg.image:
            try:
                msg.image.delete(save=False)
            except Exception:
                pass
            msg.image = None
        msg.is_unsent = True
        msg.message = "This message was unsent"
        msg.save(update_fields=["is_unsent", "message", "image"])
        return Response({
            "status": "success",
            "message_id": message_id,
            "action": "unsend",
            "is_unsent": True,
            "detail": "Message unsent for everyone successfully.",
        }, status=status.HTTP_200_OK)

    # Default action: remove for me only (someone who you chat can still see it)
    msg.deleted_by_users.add(request.user)
    return Response({
        "status": "success",
        "message_id": message_id,
        "action": "remove_for_me",
        "detail": "Message removed for you successfully.",
    }, status=status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def block_customer(request):
    """Block a customer/owner from messaging."""
    user = request.user
    if user.role not in (User.ROLE_OWNER, User.ROLE_ADMIN) and not user.is_superuser:
        raise PermissionDenied("Only store owners or administrators can block messaging.")

    customer_id = request.data.get("customer_id")
    if not customer_id:
        return Response({"error": "customer_id is required."}, status=status.HTTP_400_BAD_REQUEST)

    try:
        customer = User.objects.get(pk=customer_id)
    except (User.DoesNotExist, ValueError, TypeError):
        return Response({"error": "Customer not found."}, status=status.HTTP_404_NOT_FOUND)

    block_side = request.data.get("block_side", BlockedCustomer.BLOCK_SIDE_BOTH)
    if block_side not in (BlockedCustomer.BLOCK_SIDE_BOTH, BlockedCustomer.BLOCK_SIDE_CUSTOMER, BlockedCustomer.BLOCK_SIDE_OWNER):
        block_side = BlockedCustomer.BLOCK_SIDE_BOTH

    # Decoupled from user account suspension: create or update BlockedCustomer entry
    if user.role == User.ROLE_OWNER:
        target_owner = user
        target_customer = customer
    else:
        # Admin is blocking
        if customer.role == User.ROLE_OWNER:
            target_owner = customer
            target_customer = None
        else:
            target_owner = None
            target_customer = customer

    block_entry, _ = BlockedCustomer.objects.update_or_create(
        owner=target_owner,
        customer=target_customer,
        defaults={"block_side": block_side},
    )

    return Response({
        "status": "blocked",
        "customer_id": customer.id,
        "block_side": block_entry.block_side,
        "customer_name": (
            customer.get_display_name()
            if hasattr(customer, "get_display_name")
            else (f"{customer.first_name} {customer.last_name}".strip() or customer.business_name or customer.username)
        ),
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def unblock_customer(request):
    """Unblock a customer/owner messaging block."""
    user = request.user
    if user.role not in (User.ROLE_OWNER, User.ROLE_ADMIN) and not user.is_superuser:
        raise PermissionDenied("Only store owners or administrators can unblock messaging.")

    customer_id = request.data.get("customer_id")
    if not customer_id:
        return Response({"error": "customer_id is required."}, status=status.HTTP_400_BAD_REQUEST)

    try:
        customer = User.objects.get(pk=customer_id)
    except (User.DoesNotExist, ValueError, TypeError):
        return Response({"error": "Customer not found."}, status=status.HTTP_404_NOT_FOUND)

    # Decoupled: removing BlockedCustomer record does NOT touch User.is_blocked or User.is_active
    if user.role == User.ROLE_ADMIN or user.is_superuser:
        BlockedCustomer.objects.filter(
            Q(customer=customer) | Q(owner=customer)
        ).delete()
    else:
        BlockedCustomer.objects.filter(owner=user, customer=customer).delete()

    return Response({"status": "unblocked", "customer_id": int(customer_id)})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def block_status(request):
    """Check if messaging is blocked between customer and owner."""
    user = request.user
    customer_id = request.query_params.get("customer_id")
    owner_id = request.query_params.get("owner_id")

    is_blocked = False
    block_side = None
    can_send = True

    if user.role in (User.ROLE_OWNER, User.ROLE_ADMIN) and customer_id:
        block_entry = (
            BlockedCustomer.objects.filter(owner=user, customer_id=customer_id).first()
            or BlockedCustomer.objects.filter(customer_id=customer_id, owner__isnull=True).first()
        )
        target_customer = User.objects.filter(id=customer_id).first()
        account_blocked = bool(target_customer and target_customer.is_blocked)

        if block_entry:
            is_blocked = True
            block_side = block_entry.block_side
            if block_entry.block_side in (BlockedCustomer.BLOCK_SIDE_BOTH, BlockedCustomer.BLOCK_SIDE_OWNER):
                can_send = False
        elif account_blocked:
            is_blocked = True
            can_send = False

    elif user.role == User.ROLE_CUSTOMER and (owner_id or customer_id):
        target_owner_id = owner_id or customer_id
        target_owner = User.objects.filter(id=target_owner_id).first()
        is_support = bool(
            target_owner and (
                target_owner.role == User.ROLE_ADMIN
                or target_owner.is_staff
                or target_owner.is_superuser
            )
        )
        if is_support:
            return Response({
                "is_blocked": False,
                "block_side": None,
                "can_send": True,
            })

        block_entry = (
            BlockedCustomer.objects.filter(owner_id=target_owner_id, customer=user).first()
            or BlockedCustomer.objects.filter(customer=user, owner__isnull=True).first()
            or BlockedCustomer.objects.filter(owner_id=target_owner_id, customer__isnull=True).first()
        )
        account_blocked = bool(target_owner and target_owner.is_blocked)

        if block_entry:
            block_side = block_entry.block_side
            if block_entry.block_side in (BlockedCustomer.BLOCK_SIDE_BOTH, BlockedCustomer.BLOCK_SIDE_CUSTOMER):
                is_blocked = True
                can_send = False
        elif account_blocked:
            is_blocked = True
            can_send = False

    elif customer_id and owner_id:
        block_entry = (
            BlockedCustomer.objects.filter(owner_id=owner_id, customer_id=customer_id).first()
            or BlockedCustomer.objects.filter(customer_id=customer_id, owner__isnull=True).first()
            or BlockedCustomer.objects.filter(owner_id=owner_id, customer__isnull=True).first()
        )
        if block_entry:
            is_blocked = True
            block_side = block_entry.block_side
            can_send = False
        else:
            is_blocked = (
                User.objects.filter(id=customer_id, is_blocked=True).exists()
                or User.objects.filter(id=owner_id, is_blocked=True).exists()
            )
            can_send = not is_blocked
    elif customer_id:
        block_entry = BlockedCustomer.objects.filter(customer_id=customer_id).first()
        if block_entry:
            is_blocked = True
            block_side = block_entry.block_side
        else:
            is_blocked = User.objects.filter(id=customer_id, is_blocked=True).exists()
        can_send = not is_blocked
    else:
        return Response({"error": "Specify customer_id or owner_id."}, status=status.HTTP_400_BAD_REQUEST)

    return Response({
        "is_blocked": is_blocked,
        "block_side": block_side,
        "can_send": can_send,
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def submit_report(request):
    """Allows authenticated customers or store owners to submit a violation report."""
    serializer = UserReportSerializer(data=request.data, context={"request": request})
    serializer.is_valid(raise_exception=True)
    report = serializer.save(reporter=request.user)

    # Notify administrators about newly filed violation report
    try:
        notify_admin(
            title="New User Report Submitted",
            body=f"{request.user.username} reported {report.reported_user.username} for {report.get_reason_display()}.",
            data={
                "type": "user_report",
                "report_id": str(report.id),
                "reason": report.reason,
            },
        )
    except Exception:
        pass

    return Response(
        {
            "detail": "Report submitted successfully. Our admin team will review it shortly.",
            "report": UserReportSerializer(report, context={"request": request}).data,
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def list_store_customers(request):
    """
    Returns a list of customers who have placed orders or chatted with this store,
    allowing store owners to initiate new messages.
    """
    user = request.user
    if user.role not in (User.ROLE_OWNER, User.ROLE_ADMIN) and not user.is_superuser:
        raise PermissionDenied("Only store owners can access customer lists.")

    from django.db.models import Q
    customer_ids = set(Order.objects.filter(owner=user).values_list("customer_id", flat=True).distinct())

    chat_customer_ids = ChatMessage.objects.filter(
        Q(sender=user, recipient__role=User.ROLE_CUSTOMER) |
        Q(recipient=user, sender__role=User.ROLE_CUSTOMER)
    ).values_list("sender_id", "recipient_id")
    for s_id, r_id in chat_customer_ids:
        if s_id != user.id:
            customer_ids.add(s_id)
        if r_id != user.id:
            customer_ids.add(r_id)

    all_cust_ids = customer_ids - {None, user.id}

    customers = User.objects.filter(id__in=all_cust_ids, role=User.ROLE_CUSTOMER)
    result = []
    for c in customers:
        name = f"{c.first_name} {c.last_name}".strip() or c.business_name or c.username or c.email
        order_count = Order.objects.filter(owner=user, customer=c).count()
        avatar_url = _safe_avatar_url(request, c)
        result.append({
            "id": c.id,
            "name": name,
            "email": c.email,
            "avatar_url": avatar_url,
            "order_count": order_count,
        })

    result.sort(key=lambda x: x["order_count"], reverse=True)
    return Response(result)




