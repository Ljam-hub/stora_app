from decimal import Decimal
import base64
import json
import uuid

from django.contrib.auth import authenticate, get_user_model
from django.core.files.base import ContentFile
from django.db import transaction
from rest_framework import serializers

from accounts.models import PaymentProof, SubscriptionConfig, StoreLocation, AIInsight, PendingRegistration
from inventory.models import DEFAULT_CATEGORIES, MAX_STOCK, Category, Product
from orders.models import Order, OrderItem
from sales.models import Sale, SaleItem, CustomerCredit, CreditItem, CreditPayment
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from .models import BlockedCustomer, ChatMessage, UserReport

from .fields import UTCDateTimeField

User = get_user_model()


def canonicalize_email(email: str) -> str:
    """Normalizes an email address so that Gmail aliases (dots, +tags, googlemail)
    collapse into a single unique canonical identity (1 Gmail per user).
    Non-Gmail domains are lowercased and trimmed without altering dots/pluses.
    """
    if not email or "@" not in email:
        return (email or "").strip().lower()

    local_part, domain = email.rsplit("@", 1)
    local_part = local_part.strip().lower()
    domain = domain.strip().lower()

    if domain in ("gmail.com", "googlemail.com"):
        domain = "gmail.com"
        # Strip all dots from local part
        local_part = local_part.replace(".", "")
        # Strip plus aliases (+anything)
        local_part = local_part.split("+", 1)[0]

    return f"{local_part}@{domain}"


class UserSerializer(serializers.ModelSerializer):
    premium_until = UTCDateTimeField(read_only=True, allow_null=True)
    date_joined = UTCDateTimeField(read_only=True)
    avatar_url = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ("id", "email", "business_name", "role", "is_email_verified", "fcm_token", "is_premium", "premium_until", "date_joined", "avatar", "avatar_url", "is_blocked", "block_reason")
        read_only_fields = ("id", "is_email_verified", "is_premium", "premium_until", "date_joined", "avatar_url", "is_blocked", "block_reason")

    def get_avatar_url(self, obj):
        if getattr(obj, "avatar", None):
            try:
                request = self.context.get("request")
                if request:
                    return request.build_absolute_uri(obj.avatar.url)
                return obj.avatar.url
            except Exception:
                return None
        return None


class UserUpdateSerializer(serializers.ModelSerializer):
    remove_avatar = serializers.BooleanField(required=False, write_only=True, default=False)

    class Meta:
        model = User
        fields = ("business_name", "email", "avatar", "remove_avatar")
        extra_kwargs = {
            "avatar": {"allow_null": True, "required": False},
        }

    def validate_email(self, value):
        email = canonicalize_email(value)
        owner = self.instance
        if User.objects.filter(email__iexact=email).exclude(pk=owner.pk).exists():
            raise serializers.ValidationError("An account with this email already exists.")
        return email

    def validate_business_name(self, value):
        val = value.strip()
        if not val:
            raise serializers.ValidationError("Business name cannot be blank.")
        return val

    def update(self, instance, validated_data):
        new_email = validated_data.get("email")
        if new_email and new_email != instance.email:
            instance.email = new_email
            instance.username = new_email
            instance.is_email_verified = False
        if "business_name" in validated_data:
            instance.business_name = validated_data["business_name"]

        remove_avatar = validated_data.pop("remove_avatar", False)
        if remove_avatar:
            if instance.avatar:
                try:
                    instance.avatar.delete(save=False)
                except Exception:
                    pass
            instance.avatar = None
        elif "avatar" in validated_data:
            if validated_data["avatar"] is None:
                if instance.avatar:
                    try:
                        instance.avatar.delete(save=False)
                    except Exception:
                        pass
                instance.avatar = None
            else:
                instance.avatar = validated_data["avatar"]

        instance.save()
        return instance


class VerifyEmailSerializer(serializers.Serializer):
    email = serializers.EmailField()
    code = serializers.CharField(max_length=6, min_length=6)

    def validate_email(self, value):
        return canonicalize_email(value)

    def validate_code(self, value):
        val = value.strip()
        if not val.isdigit() or len(val) != 6:
            raise serializers.ValidationError("Verification code must be 6 digits.")
        return val


class ResendVerificationSerializer(serializers.Serializer):
    email = serializers.EmailField()

    def validate_email(self, value):
        return canonicalize_email(value)


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(required=True, write_only=True)
    new_password = serializers.CharField(required=True, min_length=8, write_only=True)


class RegisterSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, min_length=8)
    business_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    role = serializers.ChoiceField(choices=(("owner", "Store Owner"), ("customer", "Customer")), default="owner")

    def validate(self, attrs):
        raw_email = (attrs.get("email") or "").strip().lower()
        email = canonicalize_email(raw_email)
        attrs["email"] = email
        role = attrs.get("role", "owner")

        # Check existing user accounts
        existing_user = User.objects.filter(email__iexact=email).first()
        if existing_user:
            if getattr(existing_user, "is_blocked", False) or not existing_user.is_active:
                raise serializers.ValidationError({"email": "This account has been suspended or blocked. You cannot register with this email."})
            if existing_user.role == "customer" and role == "owner":
                raise serializers.ValidationError({"email": "This email is registered as a Customer account and cannot be used in the Store Owner app."})
            elif existing_user.role in ("owner", "admin") and role == "customer":
                raise serializers.ValidationError({"email": "This email is registered as a Store Owner account and cannot be used in the Customer app."})
            else:
                raise serializers.ValidationError({"email": "An account with this email already exists."})

        # Check pending unverified registrations
        pending = PendingRegistration.objects.filter(email__iexact=email).first()
        if pending and pending.is_valid():
            if pending.role != role:
                other_role = "Customer" if pending.role == "customer" else "Store Owner"
                app_target = "Store Owner" if role == "owner" else "Customer"
                raise serializers.ValidationError({"email": f"This email has a pending {other_role} registration and cannot be used in the {app_target} app."})
            if raw_email != pending.email:
                raise serializers.ValidationError({"email": "A registration with this email already exists."})
            # If same exact email, allow re-registration to refresh the verification code and credentials cleanly

        return attrs


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)
    app_role = serializers.CharField(required=False, allow_blank=True, default="")

    def validate(self, attrs):
        email = canonicalize_email(attrs["email"])
        password = attrs["password"]
        app_role = (attrs.get("app_role") or "").strip().lower()

        user = User.objects.filter(email__iexact=email).order_by("-is_active", "-id").first()
        if user is None:
            raise serializers.ValidationError("Invalid email or password.")

        if getattr(user, "is_blocked", False) or not user.is_active:
            reason = f" Reason: {user.block_reason}" if getattr(user, "block_reason", None) else ""
            raise serializers.ValidationError(f"Your account has been suspended or blocked.{reason} Please contact support.")

        authed = authenticate(username=user.username, password=password)
        if authed is None or not authed.is_active or getattr(authed, "is_blocked", False):
            raise serializers.ValidationError("Invalid email or password.")

        # Enforce role exclusivity for apps
        if app_role == "owner":
            if authed.role == "customer":
                raise serializers.ValidationError("This email is registered as a Customer. Please log in using the Stora Customer app.")
        elif app_role == "customer":
            if authed.role in ("owner", "admin"):
                raise serializers.ValidationError("This email is registered as a Store Owner. Please log in using the Stora Owner app.")

        attrs["user"] = authed
        return attrs


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ("id", "name", "is_hidden")

    def validate_name(self, value):
        name = value.strip()
        if not name:
            raise serializers.ValidationError("Category name is required.")
        owner = self.context["request"].user
        if self.instance:
            if Category.objects.filter(owner=owner, name__iexact=name).exclude(pk=self.instance.pk).exists():
                raise serializers.ValidationError("You already have a category with this name.")
        else:
            if Category.objects.filter(owner=owner, name__iexact=name, is_archived=False).exists():
                raise serializers.ValidationError("You already have this category.")
        return name

    def create(self, validated_data):
        owner = validated_data.get("owner") or self.context["request"].user
        name = validated_data.get("name")
        existing = Category.objects.filter(owner=owner, name__iexact=name).first()
        if existing:
            existing.is_archived = False
            existing.is_hidden = validated_data.get("is_hidden", False)
            existing.name = name
            existing.save()
            return existing
        return super().create(validated_data)


class ProductSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(required=False, allow_blank=False)
    image = serializers.CharField(required=False, allow_null=True, allow_blank=True, write_only=True)
    image_url = serializers.SerializerMethodField()
    store_name = serializers.CharField(source="owner.business_name", read_only=True)
    store_avatar_url = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = (
            "id",
            "name",
            "category",
            "category_name",
            "price",
            "stock",
            "barcode",
            "image",
            "image_url",
            "bio",
            "owner",
            "store_name",
            "store_avatar_url",
        )
        read_only_fields = ("id", "owner", "store_name", "store_avatar_url", "image_url")
        extra_kwargs = {
            "category": {"required": False},
            "barcode": {"required": False, "allow_null": True, "allow_blank": True},
            "bio": {"required": False, "allow_blank": True},
        }

    def get_image_url(self, obj):
        if obj.image:
            try:
                url = obj.image.url
                if url and not url.startswith("http://") and not url.startswith("https://") and not url.startswith("/"):
                    url = f"/{url}"
                request = self.context.get("request")
                if request and url:
                    return request.build_absolute_uri(url)
                return url
            except Exception:
                return None
        return None

    def get_store_avatar_url(self, obj):
        if obj.owner and getattr(obj.owner, "avatar", None):
            try:
                url = obj.owner.avatar.url
                if url and not url.startswith("http://") and not url.startswith("https://") and not url.startswith("/"):
                    url = f"/{url}"
                request = self.context.get("request")
                if request and url:
                    return request.build_absolute_uri(url)
                return url
            except Exception:
                return None
        return None

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["category_name"] = instance.category.name if instance.category else ""
        data["store_name"] = (instance.owner.business_name if instance.owner and instance.owner.business_name else (instance.owner.username if instance.owner else ""))
        data["bio"] = instance.bio or ""
        data["owner"] = instance.owner_id
        data["price"] = f"{instance.price:.2f}"
        encoded_image = self._encode_image(instance)
        data["image"] = encoded_image or data.get("image_url")
        return data

    def validate_stock(self, value):
        if value < 0:
            raise serializers.ValidationError("Stock can't be negative.")
        if value > MAX_STOCK:
            raise serializers.ValidationError(f"Stock can't exceed {MAX_STOCK}.")
        return value

    def validate_barcode(self, value):
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        owner = None
        if self.instance:
            owner = self.instance.owner
        elif "request" in self.context:
            owner = self.context["request"].user
        if owner:
            qs = Product.objects.filter(owner=owner, barcode=value)
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError("A product with this barcode already exists in your store.")
        return value

    def create(self, validated_data):
        owner = validated_data.pop("owner", None) or self.context["request"].user
        category = self._resolve_category(validated_data, owner)
        image_payload = validated_data.pop("image", None)
        product = Product.objects.create(owner=owner, category=category, **validated_data)
        self._apply_image(product, image_payload)
        return product

    def update(self, instance, validated_data):
        owner = instance.owner
        validated_data.pop("owner", None)
        if "category_name" in validated_data or "category" in validated_data:
            instance.category = self._resolve_category(validated_data, owner)
        image_payload = validated_data.pop("image", serializers.empty)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if image_payload is not serializers.empty:
            self._apply_image(instance, image_payload)
        return instance

    def _resolve_category(self, validated_data, owner):
        category = validated_data.pop("category", None)
        category_name = (validated_data.pop("category_name", None) or "").strip()
        if category is not None:
            if category.owner_id != owner.id:
                raise serializers.ValidationError({"category": "Invalid category."})
            return category
        if not category_name:
            raise serializers.ValidationError({"category_name": "Please select or add a category."})
        category, _ = Category.objects.get_or_create(
            owner=owner,
            name=category_name,
            defaults={"is_archived": False, "is_hidden": False},
        )
        if category.is_archived:
            category.is_archived = False
            category.save(update_fields=["is_archived"])
        return category

    @staticmethod
    def _encode_image(instance):
        if not instance.image:
            return None
        try:
            instance.image.open("rb")
            encoded = base64.b64encode(instance.image.read()).decode("ascii")
            instance.image.close()
            return encoded
        except Exception:
            try:
                if hasattr(instance.image, "url"):
                    return instance.image.url
            except Exception:
                pass
            return None

    @staticmethod
    def _apply_image(product, payload):
        if not payload:
            if product.image:
                product.image.delete(save=True)
            return
        raw = payload
        if isinstance(raw, str) and "base64," in raw:
            raw = raw.split("base64,", 1)[1]
        try:
            content = base64.b64decode(raw)
        except Exception as exc:
            raise serializers.ValidationError({"image": "Invalid image data."}) from exc
        if product.image:
            try:
                product.image.delete(save=False)
            except Exception:
                pass
        product.image.save(f"{uuid.uuid4().hex}.jpg", ContentFile(content), save=True)


class SaleItemWriteSerializer(serializers.Serializer):
    product = serializers.IntegerField()
    quantity = serializers.IntegerField(min_value=1)


class SaleItemReadSerializer(serializers.ModelSerializer):
    product_price = serializers.DecimalField(
        source="unit_price", max_digits=10, decimal_places=2
    )

    class Meta:
        model = SaleItem
        fields = ("product", "product_name", "product_price", "quantity")


class SaleSerializer(serializers.ModelSerializer):
    date = UTCDateTimeField(source="created_at", read_only=True)
    items = SaleItemWriteSerializer(many=True, write_only=True)
    line_items = SaleItemReadSerializer(source="items", many=True, read_only=True)
    customer_name = serializers.CharField(required=False, default="Walk-in Customer")
    receipt_number = serializers.CharField(read_only=True)
    order_id = serializers.IntegerField(source="order.id", read_only=True, allow_null=True)
    channel = serializers.CharField(read_only=True)

    class Meta:
        model = Sale
        fields = (
            "id",
            "date",
            "total",
            "customer_name",
            "receipt_number",
            "order_id",
            "channel",
            "items",
            "line_items",
        )
        read_only_fields = ("total", "receipt_number", "order_id", "channel")

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["items"] = data.pop("line_items")
        data["total"] = f"{instance.total:.2f}"
        is_online = (
            bool(instance.order_id)
            or (instance.receipt_number and instance.receipt_number.startswith("ORD-"))
            or instance.channel == "online_order"
        )
        if is_online:
            data["channel"] = "online_order"
            if not data.get("receipt_number"):
                data["receipt_number"] = f"ORD-{instance.order_id or instance.id}"
            if not data.get("order_id") and instance.order_id:
                data["order_id"] = instance.order_id
            elif not data.get("order_id") and instance.receipt_number and instance.receipt_number.startswith("ORD-"):
                try:
                    data["order_id"] = int(instance.receipt_number.replace("ORD-", ""))
                except (ValueError, TypeError):
                    pass
        else:
            if not data.get("receipt_number"):
                data["receipt_number"] = f"POS-{instance.id}"
        if not data.get("customer_name"):
            data["customer_name"] = "Customer" if is_online else "Walk-in Customer"
        return data

    def create(self, validated_data):
        owner = self.context["request"].user
        raw_items = validated_data.pop("items")
        cust_name = validated_data.get("customer_name", "Walk-in Customer")
        if not cust_name or not cust_name.strip():
            cust_name = "Walk-in Customer"
        else:
            cust_name = cust_name.strip()
        with transaction.atomic():
            sale = Sale.objects.create(
                owner=owner,
                total=0,
                customer_name=cust_name,
                channel="in_store",
            )
            sale.receipt_number = f"POS-{sale.id}"
            sale.save(update_fields=["receipt_number"])
            total = 0
            for raw in raw_items:
                try:
                    product = (
                        Product.objects.select_for_update()
                        .select_related("category")
                        .get(pk=raw["product"], owner=owner)
                    )
                except Product.DoesNotExist as exc:
                    raise serializers.ValidationError(
                        {"items": f"Product {raw['product']} was not found."}
                    ) from exc
                qty = raw["quantity"]
                if product.stock < qty:
                    raise serializers.ValidationError(
                        {"items": f"Not enough stock for {product.name}."}
                    )
                product.stock -= qty
                product.save(update_fields=["stock", "updated_at"])
                SaleItem.objects.create(
                    sale=sale,
                    product=product,
                    product_name=product.name,
                    quantity=qty,
                    unit_price=product.price,
                )
                total += qty * product.price
            sale.total = total
            sale.save(update_fields=["total"])
        return sale


class CreditItemSerializer(serializers.ModelSerializer):
    subtotal = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)

    class Meta:
        model = CreditItem
        fields = ("id", "product", "product_name", "quantity", "unit_price", "subtotal")
        read_only_fields = ("id", "subtotal")


class CreditPaymentSerializer(serializers.ModelSerializer):
    paid_at = UTCDateTimeField(required=False)

    class Meta:
        model = CreditPayment
        fields = ("id", "amount", "payment_method", "notes", "paid_at")
        read_only_fields = ("id",)


class CustomerCreditSerializer(serializers.ModelSerializer):
    items = CreditItemSerializer(many=True, required=False)
    payments = CreditPaymentSerializer(many=True, read_only=True)
    created_at = UTCDateTimeField(read_only=True)
    updated_at = UTCDateTimeField(read_only=True)
    balance = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    is_fully_paid = serializers.BooleanField(read_only=True)
    is_overdue = serializers.BooleanField(read_only=True)

    class Meta:
        model = CustomerCredit
        fields = (
            "id",
            "customer_name",
            "customer_phone",
            "total_amount",
            "amount_paid",
            "balance",
            "due_date",
            "status",
            "notes",
            "is_fully_paid",
            "is_overdue",
            "items",
            "payments",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "amount_paid",
            "balance",
            "is_fully_paid",
            "is_overdue",
            "created_at",
            "updated_at",
        )

    def validate(self, data):
        total = data.get("total_amount")
        items = data.get("items")
        if self.instance is None:
            if (total is None or total <= Decimal("0.00")) and not items:
                raise serializers.ValidationError("Total amount or items must be provided.")
        return data

    def create(self, validated_data):
        owner = self.context["request"].user
        items_data = validated_data.pop("items", [])
        credit = CustomerCredit.objects.create(owner=owner, **validated_data)

        computed_total = Decimal("0.00")
        for item_data in items_data:
            c_item = CreditItem.objects.create(credit=credit, **item_data)
            computed_total += c_item.subtotal

        if credit.total_amount <= Decimal("0.00") and computed_total > Decimal("0.00"):
            credit.total_amount = computed_total
            credit.save(update_fields=["total_amount"])

        credit.recalculate_totals()
        return credit

    def update(self, instance, validated_data):
        items_data = validated_data.pop("items", None)
        instance = super().update(instance, validated_data)

        if items_data is not None:
            instance.items.all().delete()
            computed_total = Decimal("0.00")
            for item_data in items_data:
                c_item = CreditItem.objects.create(credit=instance, **item_data)
                computed_total += c_item.subtotal
            if "total_amount" not in validated_data and computed_total > Decimal("0.00"):
                instance.total_amount = computed_total
                instance.save(update_fields=["total_amount"])

        instance.recalculate_totals()
        return instance


class PaymentProofSerializer(serializers.ModelSerializer):
    submitted_at = UTCDateTimeField(read_only=True)
    reviewed_at = UTCDateTimeField(read_only=True, allow_null=True)

    class Meta:
        model = PaymentProof
        fields = (
            "id",
            "reference_number",
            "amount",
            "status",
            "submitted_at",
            "reviewed_at",
        )
        read_only_fields = ("id", "status", "submitted_at", "reviewed_at")

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["amount"] = f"{instance.amount:.2f}"
        return data


class PaymentProofUploadSerializer(serializers.Serializer):
    reference_number = serializers.CharField(max_length=100)
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.01"))
    screenshot = serializers.ImageField()

    def validate_reference_number(self, value):
        val = value.strip()
        if not val:
            raise serializers.ValidationError("Reference number is required.")
        return val


class SubscriptionConfigSerializer(serializers.ModelSerializer):
    qr_code = serializers.SerializerMethodField()

    class Meta:
        model = SubscriptionConfig
        fields = ("monthly_price", "gcash_number", "gcash_name", "qr_code", "updated_at")

    def get_qr_code(self, instance):
        if instance.qr_code:
            request = self.context.get("request")
            if request:
                return request.build_absolute_uri(instance.qr_code.url)
            return instance.qr_code.url
        return None

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["monthly_price"] = f"{instance.monthly_price:.2f}"
        return data


class AccountStatusSerializer(serializers.Serializer):
    is_premium = serializers.BooleanField()
    premium_until = UTCDateTimeField(allow_null=True)
    trial_started_at = UTCDateTimeField()
    trial_ends_at = UTCDateTimeField()
    product_count = serializers.IntegerField()
    product_limit = serializers.IntegerField(allow_null=True)
    days_left = serializers.IntegerField()
    can_add_product = serializers.BooleanField()
    monthly_price = serializers.DecimalField(max_digits=8, decimal_places=2)
    gcash_number = serializers.CharField()
    gcash_name = serializers.CharField()
    qr_code = serializers.CharField(allow_null=True, required=False)
    latest_payment_proof = PaymentProofSerializer(allow_null=True, required=False)
    payment_proofs = PaymentProofSerializer(many=True, required=False)


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()

    def validate_email(self, value):
        return canonicalize_email(value)


class ResetPasswordSerializer(serializers.Serializer):
    token = serializers.CharField()
    new_password = serializers.CharField(min_length=8, write_only=True)


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token["email"] = user.email
        token["role"] = getattr(user, "role", "owner")
        token["business_name"] = getattr(user, "business_name", "")
        return token

    def validate(self, attrs):
        data = super().validate(attrs)
        if getattr(self.user, "is_blocked", False) or not self.user.is_active:
            raise serializers.ValidationError("Your account has been suspended or blocked. Please contact support.")
        data["user"] = {
            "id": self.user.id,
            "email": self.user.email,
            "role": getattr(self.user, "role", "owner"),
            "business_name": getattr(self.user, "business_name", ""),
            "is_premium": getattr(self.user, "is_premium", False),
            "is_blocked": getattr(self.user, "is_blocked", False),
        }
        return data


class OrderItemSerializer(serializers.ModelSerializer):
    subtotal = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)

    class Meta:
        model = OrderItem
        fields = ("id", "product", "product_name", "quantity", "unit_price", "subtotal")


class OrderItemCreateSerializer(serializers.ModelSerializer):
    quantity = serializers.IntegerField(min_value=1)

    class Meta:
        model = OrderItem
        fields = ("product", "product_name", "quantity", "unit_price")


class OrderSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(many=True, read_only=True)
    items_data = OrderItemCreateSerializer(many=True, write_only=True, required=False)
    created_at = UTCDateTimeField(read_only=True)
    expires_at = UTCDateTimeField(read_only=True)
    total_amount = serializers.SerializerMethodField()
    customer_email = serializers.SerializerMethodField()
    customer_avatar_url = serializers.SerializerMethodField()
    store_avatar_url = serializers.SerializerMethodField()
    store_name = serializers.CharField(source="owner.business_name", read_only=True, default="")
    latest_message = serializers.SerializerMethodField()
    unread_message_count = serializers.SerializerMethodField()
    receipt_number = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = (
            "id",
            "receipt_number",
            "owner",
            "store_name",
            "store_avatar_url",
            "customer",
            "customer_name",
            "customer_email",
            "customer_avatar_url",
            "customer_phone",
            "customer_address",
            "notes",
            "payment_method",
            "status",
            "decline_reason",
            "counter_notes",
            "counter_price",
            "created_at",
            "expires_at",
            "total_amount",
            "items",
            "items_data",
            "latest_message",
            "unread_message_count",
        )
        read_only_fields = (
            "id",
            "receipt_number",
            "store_name",
            "store_avatar_url",
            "customer",
            "customer_email",
            "status",
            "decline_reason",
            "counter_notes",
            "counter_price",
            "created_at",
            "expires_at",
            "total_amount",
            "items",
            "latest_message",
            "unread_message_count",
        )

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        if not ret.get("customer_name") and instance.customer:
            if hasattr(instance.customer, "get_display_name"):
                ret["customer_name"] = instance.customer.get_display_name()
            else:
                ret["customer_name"] = (
                    f"{instance.customer.first_name} {instance.customer.last_name}".strip()
                    or instance.customer.business_name
                    or instance.customer.username
                )
        return ret

    def get_receipt_number(self, obj):
        return f"ORD-{obj.id}"

    def get_total_amount(self, obj):
        if obj.status in (Order.STATUS_ACCEPTED, Order.STATUS_READY, Order.STATUS_COUNTER_OFFER) and obj.counter_price is not None and obj.counter_price > 0:
            return f"{obj.counter_price:.2f}"
        return f"{obj.total_amount():.2f}"

    def get_customer_email(self, obj):
        if obj.customer and obj.customer.email:
            return obj.customer.email
        if obj.customer and obj.customer.username and "@" in obj.customer.username:
            return obj.customer.username
        return ""

    def get_customer_avatar_url(self, obj):
        if obj.customer and getattr(obj.customer, "avatar", None):
            try:
                request = self.context.get("request")
                if request:
                    return request.build_absolute_uri(obj.customer.avatar.url)
                return obj.customer.avatar.url
            except Exception:
                return None
        return None

    def get_store_avatar_url(self, obj):
        if obj.owner and getattr(obj.owner, "avatar", None):
            try:
                request = self.context.get("request")
                if request:
                    return request.build_absolute_uri(obj.owner.avatar.url)
                return obj.owner.avatar.url
            except Exception:
                return None
        return None

    def get_latest_message(self, obj):
        msg = obj.chat_messages.order_by("-created_at").first()

        if msg:
            request = self.context.get("request")
            user = request.user if (request and request.user.is_authenticated) else None
            is_me = (msg.sender_id == user.id) if user else False
            sender_name = ""
            if hasattr(msg.sender, "get_display_name"):
                sender_name = msg.sender.get_display_name()
            elif msg.sender.role in ("owner", "admin") and msg.sender.business_name:
                sender_name = msg.sender.business_name
            else:
                sender_name = f"{msg.sender.first_name} {msg.sender.last_name}".strip() or msg.sender.username

            msg_text = msg.message
            if getattr(msg, "is_unsent", False):
                msg_text = "You unsent a message" if is_me else "This message was unsent"
            elif msg.image and not msg_text:
                msg_text = "Photo sent"

            return {
                "id": msg.id,
                "message": msg_text,
                "sender_id": msg.sender_id,
                "sender_name": sender_name,
                "sender_role": getattr(msg.sender, "role", "unknown"),
                "is_me": is_me,
                "is_read": msg.is_read,
                "is_unsent": getattr(msg, "is_unsent", False),
                "created_at": msg.created_at.isoformat(),
            }
        return None

    def get_unread_message_count(self, obj):
        request = self.context.get("request")
        if not request or not request.user.is_authenticated:
            return 0
        user = request.user
        return obj.chat_messages.filter(recipient=user, is_read=False, is_unsent=False).count()

    def validate(self, attrs):
        if self.instance is None:
            items = attrs.get("items_data", [])
            if not items:
                raise serializers.ValidationError({"items_data": "Order must contain at least one item."})
            owner = attrs.get("owner")
            if not owner:
                raise serializers.ValidationError({"owner": "Owner is required."})
            for item in items:
                prod = item.get("product")
                if not prod:
                    raise serializers.ValidationError({"items_data": "Each line item must reference a valid product."})
                if prod.owner_id != owner.id:
                    raise serializers.ValidationError({"items_data": "All products must belong to the store owner."})
        return super().validate(attrs)

    def create(self, validated_data):
        items_data = validated_data.pop("items_data", [])
        request = self.context.get("request")
        customer = request.user if request and request.user.is_authenticated else None
        with transaction.atomic():
            order = Order.objects.create(customer=customer, **validated_data)
            for item_data in items_data:
                product = item_data["product"]
                item_data["unit_price"] = product.price
                if not item_data.get("product_name"):
                    item_data["product_name"] = product.name
                OrderItem.objects.create(order=order, **item_data)
        return order


class OrderDeclineSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class OrderCounterSerializer(serializers.Serializer):
    notes = serializers.CharField(required=True)
    counter_price = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, allow_null=True, min_value=Decimal('0.01'))


class FCMTokenSerializer(serializers.Serializer):
    fcm_token = serializers.CharField(max_length=255, required=True)


class StoreLocationSerializer(serializers.ModelSerializer):
    payment_qr_code = serializers.ImageField(required=False, allow_null=True)
    payment_qr_url = serializers.SerializerMethodField()
    payment_accounts = serializers.JSONField(required=False)
    show_single_account = serializers.BooleanField(required=False)

    class Meta:
        model = StoreLocation
        fields = (
            "id",
            "latitude",
            "longitude",
            "address",
            "payment_phone_number",
            "payment_account_name",
            "payment_qr_code",
            "payment_qr_url",
            "accept_gcash_payments",
            "payment_accounts",
            "show_single_account",
            "is_visible",
            "is_open",
            "updated_at",
        )
        read_only_fields = ("id", "updated_at", "payment_qr_url")

    def to_internal_value(self, data):
        data = data.copy() if hasattr(data, "copy") else dict(data)
        pa = data.get("payment_accounts")
        if isinstance(pa, str):
            try:
                data["payment_accounts"] = json.loads(pa)
            except Exception:
                pass
        ssa = data.get("show_single_account")
        if isinstance(ssa, str):
            data["show_single_account"] = ssa.lower() in ("true", "1")
        return super().to_internal_value(data)

    def get_payment_qr_url(self, obj):
        if not obj.payment_qr_code:
            return None
        request = self.context.get("request")
        if request:
            try:
                return request.build_absolute_uri(obj.payment_qr_code.url)
            except Exception:
                pass
        return getattr(obj.payment_qr_code, "url", None)

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        qr_url = ret.get("payment_qr_url")
        if not qr_url and getattr(instance, "payment_qr_code", None):
            try:
                qr_url = instance.payment_qr_code.url
            except Exception:
                qr_url = None
        ret["payment_qr_url"] = qr_url
        return ret



class AIInsightSerializer(serializers.ModelSerializer):
    created_at = UTCDateTimeField(read_only=True)

    class Meta:
        model = AIInsight
        fields = (
            "id",
            "title",
            "description",
            "category",
            "priority",
            "action_label",
            "action_target",
            "is_dismissed",
            "created_at",
        )
        read_only_fields = ("id", "created_at")


BusinessInsightSerializer = AIInsightSerializer


class ChatMessageSerializer(serializers.ModelSerializer):
    sender_id = serializers.IntegerField(source="sender.id", read_only=True)
    sender_name = serializers.SerializerMethodField()
    sender_role = serializers.CharField(source="sender.role", read_only=True)
    sender_avatar_url = serializers.SerializerMethodField()
    recipient_id = serializers.IntegerField(source="recipient.id", read_only=True)
    recipient_name = serializers.SerializerMethodField()
    recipient_avatar_url = serializers.SerializerMethodField()
    order_title = serializers.SerializerMethodField()
    image_url = serializers.SerializerMethodField()
    is_me = serializers.SerializerMethodField()
    created_at = UTCDateTimeField(read_only=True)

    class Meta:
        model = ChatMessage
        fields = (
            "id",
            "sender",
            "sender_id",
            "sender_name",
            "sender_role",
            "sender_avatar_url",
            "recipient",
            "recipient_id",
            "recipient_name",
            "recipient_avatar_url",
            "order",
            "order_title",
            "message",
            "image",
            "image_url",
            "is_read",
            "is_unsent",
            "is_me",
            "created_at",
        )
        read_only_fields = ("id", "sender", "sender_id", "recipient_id", "is_read", "is_unsent", "is_me", "created_at", "image_url", "sender_avatar_url", "recipient_avatar_url")
        extra_kwargs = {
            "image": {"required": False, "allow_null": True},
            "message": {"required": False, "allow_blank": True},
            "order": {"required": False, "allow_null": True},
        }

    def get_is_me(self, obj):
        req = self.context.get("request")
        if req and hasattr(req, "user") and req.user.is_authenticated:
            return obj.sender_id == req.user.id
        return False

    def get_sender_name(self, obj):
        if obj.sender.role == "admin" or obj.sender.is_superuser or obj.sender.is_staff:
            return "STORA Support"
        if hasattr(obj.sender, "get_display_name"):
            return obj.sender.get_display_name()
        if obj.sender.role == "owner" and obj.sender.business_name:
            return obj.sender.business_name
        return f"{obj.sender.first_name} {obj.sender.last_name}".strip() or obj.sender.business_name or obj.sender.username

    def get_recipient_name(self, obj):
        if obj.recipient.role == "admin" or obj.recipient.is_superuser or obj.recipient.is_staff:
            return "STORA Support"
        if hasattr(obj.recipient, "get_display_name"):
            return obj.recipient.get_display_name()
        if obj.recipient.role == "owner" and obj.recipient.business_name:
            return obj.recipient.business_name
        return f"{obj.recipient.first_name} {obj.recipient.last_name}".strip() or obj.recipient.business_name or obj.recipient.username

    def get_sender_avatar_url(self, obj):
        if not obj.sender:
            return None
        req = self.context.get("request")
        if getattr(obj.sender, "avatar", None):
            try:
                return req.build_absolute_uri(obj.sender.avatar.url) if req else obj.sender.avatar.url
            except Exception:
                pass
        if obj.sender.role == "admin" or obj.sender.is_superuser or obj.sender.is_staff:
            try:
                from api.views import get_support_user
                sup = get_support_user()
                if sup and getattr(sup, "avatar", None):
                    return req.build_absolute_uri(sup.avatar.url) if req else sup.avatar.url
            except Exception:
                pass
        return None

    def get_recipient_avatar_url(self, obj):
        if not obj.recipient:
            return None
        req = self.context.get("request")
        if getattr(obj.recipient, "avatar", None):
            try:
                return req.build_absolute_uri(obj.recipient.avatar.url) if req else obj.recipient.avatar.url
            except Exception:
                pass
        if obj.recipient.role == "admin" or obj.recipient.is_superuser or obj.recipient.is_staff:
            try:
                from api.views import get_support_user
                sup = get_support_user()
                if sup and getattr(sup, "avatar", None):
                    return req.build_absolute_uri(sup.avatar.url) if req else sup.avatar.url
            except Exception:
                pass
        return None

    def get_order_title(self, obj):
        if obj.order_id:
            return f"Order #{obj.order_id}"
        return None

    def get_image_url(self, obj):
        if obj.image:
            try:
                request = self.context.get("request")
                if request:
                    return request.build_absolute_uri(obj.image.url)
                return obj.image.url
            except Exception:
                return None
        return None


class BlockedCustomerSerializer(serializers.ModelSerializer):
    customer_email = serializers.CharField(source="customer.email", read_only=True, default="")
    customer_name = serializers.SerializerMethodField()
    owner_email = serializers.CharField(source="owner.email", read_only=True, default="")
    owner_name = serializers.SerializerMethodField()
    block_side_display = serializers.CharField(source="get_block_side_display", read_only=True)
    created_at = UTCDateTimeField(read_only=True)

    class Meta:
        model = BlockedCustomer
        fields = (
            "id",
            "owner",
            "owner_email",
            "owner_name",
            "customer",
            "customer_email",
            "customer_name",
            "block_side",
            "block_side_display",
            "created_at",
        )
        read_only_fields = ("id", "owner", "created_at")

    def get_customer_name(self, obj):
        if not obj.customer:
            return "—"
        return f"{obj.customer.first_name} {obj.customer.last_name}".strip() or obj.customer.username

    def get_owner_name(self, obj):
        if not obj.owner:
            return "—"
        return obj.owner.business_name or f"{obj.owner.first_name} {obj.owner.last_name}".strip() or obj.owner.username


class UserReportSerializer(serializers.ModelSerializer):
    reporter = serializers.PrimaryKeyRelatedField(read_only=True)
    reporter_email = serializers.CharField(source="reporter.email", read_only=True)
    reporter_name = serializers.SerializerMethodField()
    reporter_role = serializers.CharField(source="reporter.role", read_only=True)

    reported_user = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    reported_user_email = serializers.CharField(source="reported_user.email", read_only=True)
    reported_user_name = serializers.SerializerMethodField()
    reported_user_role = serializers.CharField(source="reported_user.role", read_only=True)

    reason_display = serializers.CharField(source="get_reason_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    attachment_url = serializers.SerializerMethodField()
    created_at = UTCDateTimeField(read_only=True)

    class Meta:
        model = UserReport
        fields = (
            "id",
            "reporter",
            "reporter_email",
            "reporter_name",
            "reporter_role",
            "reported_user",
            "reported_user_email",
            "reported_user_name",
            "reported_user_role",
            "reason",
            "reason_display",
            "description",
            "order",
            "attachment",
            "attachment_url",
            "status",
            "status_display",
            "created_at",
        )
        read_only_fields = (
            "id",
            "reporter",
            "status",
            "created_at",
        )

    def get_reporter_name(self, obj):
        if obj.reporter.role == "owner":
            return obj.reporter.business_name or f"{obj.reporter.first_name} {obj.reporter.last_name}".strip() or obj.reporter.username
        return f"{obj.reporter.first_name} {obj.reporter.last_name}".strip() or obj.reporter.username

    def get_reported_user_name(self, obj):
        if obj.reported_user.role == "owner":
            return obj.reported_user.business_name or f"{obj.reported_user.first_name} {obj.reported_user.last_name}".strip() or obj.reported_user.username
        return f"{obj.reported_user.first_name} {obj.reported_user.last_name}".strip() or obj.reported_user.username

    def get_attachment_url(self, obj):
        if obj.attachment:
            request = self.context.get("request")
            if request:
                return request.build_absolute_uri(obj.attachment.url)
            return obj.attachment.url
        return None

    def validate(self, attrs):
        request = self.context.get("request")
        reporter = getattr(request, "user", None)
        reported_user = attrs.get("reported_user")

        if reported_user and (reported_user.is_staff or reported_user.is_superuser or getattr(reported_user, "role", None) == "admin"):
            raise serializers.ValidationError({"reported_user": "Administrative accounts cannot be reported."})

        if reporter and reported_user and reporter == reported_user:
            raise serializers.ValidationError({"reported_user": "You cannot file a report against yourself."})

        if reporter and getattr(reporter, "is_authenticated", False) and reported_user:
            # Check for existing pending report against the same user
            existing = UserReport.objects.filter(
                reporter=reporter,
                reported_user=reported_user,
                status=UserReport.STATUS_PENDING,
            ).exists()
            if existing:
                raise serializers.ValidationError({
                    "detail": "You already have a pending report against this user under review by our admin team."
                })

        order = attrs.get("order")
        if order and reporter and getattr(reporter, "is_authenticated", False):
            if reporter.id not in (order.owner_id, order.customer_id) or (reported_user and reported_user.id not in (order.owner_id, order.customer_id)):
                raise serializers.ValidationError({"order": "The specified order is not associated with this report."})

        return attrs



