"""
Views for Excel launch code functionality.

Uses stateless signed tokens (django.core.signing.TimestampSigner) -
no database models or cache storage required.
"""

import hashlib

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.signing import BadSignature, SignatureExpired

from drf_spectacular.utils import PolymorphicProxySerializer, extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from ccc.api_schema import DetailSerializer, FieldErrorsSerializer

from .excel_launch_utils import EXCEL_LAUNCH_MAX_AGE, create_launch_code, verify_launch_code
from .models import MetadataTable
from .serializers import (
    ExcelLaunchClaimResponseSerializer,
    ExcelLaunchClaimSerializer,
    ExcelLaunchCodeSerializer,
    ExcelLaunchCreateSerializer,
)

User = get_user_model()


class LaunchCodeClaimThrottle(AnonRateThrottle):
    """Rate limit for launch code claim attempts to prevent brute force."""

    rate = "10/minute"


def _user_can_access_table(user, table):
    """Check if user has read access to the specified table."""
    if table.owner == user:
        return True
    if table.lab_group and user in table.lab_group.members.all():
        return True
    if user.is_superuser:
        return True
    return False


class ExcelLaunchCreateView(APIView):
    """Create a signed launch code for opening a table in the Excel add-in."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["excel-launch"],
        request=ExcelLaunchCreateSerializer,
        responses={
            201: ExcelLaunchCodeSerializer,
            400: FieldErrorsSerializer,
            403: DetailSerializer,
            404: DetailSerializer,
        },
    )
    def post(self, request):
        """Create and return a signed launch code."""
        serializer = ExcelLaunchCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        table_id = serializer.validated_data["table_id"]

        try:
            table = MetadataTable.objects.get(id=table_id)
        except MetadataTable.DoesNotExist:
            return Response(
                {"detail": "Table not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        if not _user_can_access_table(request.user, table):
            return Response(
                {"detail": "You do not have access to this table"},
                status=status.HTTP_403_FORBIDDEN,
            )

        code = create_launch_code(request.user.id, table.id)

        return Response(
            {
                "code": code,
                "table_id": table.id,
                "table_name": table.name,
                "expires_in": EXCEL_LAUNCH_MAX_AGE,
            },
            status=status.HTTP_201_CREATED,
        )


class ExcelLaunchClaimView(APIView):
    """Exchange a signed launch code for JWT tokens and table information."""

    permission_classes = [AllowAny]
    throttle_classes = [LaunchCodeClaimThrottle]

    @extend_schema(
        tags=["excel-launch"],
        auth=[],
        request=ExcelLaunchClaimSerializer,
        responses={
            200: ExcelLaunchClaimResponseSerializer,
            400: PolymorphicProxySerializer(
                component_name="ExcelLaunchClaimRejected",
                serializers=[DetailSerializer, FieldErrorsSerializer],
                resource_type_field_name=None,
            ),
            404: DetailSerializer,
            410: DetailSerializer,
        },
    )
    def post(self, request):
        """Verify a launch code and return JWT tokens."""
        serializer = ExcelLaunchClaimSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        code = serializer.validated_data["code"].strip()

        try:
            payload = verify_launch_code(code)
        except SignatureExpired:
            return Response(
                {"detail": "This launch code has expired"},
                status=status.HTTP_410_GONE,
            )
        except BadSignature:
            return Response(
                {"detail": "Invalid launch code"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            user = User.objects.get(id=payload["user_id"], is_active=True)
        except User.DoesNotExist:
            return Response(
                {"detail": "User not found"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            table = MetadataTable.objects.get(id=payload["table_id"])
        except MetadataTable.DoesNotExist:
            return Response(
                {"detail": "Table not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        if not _user_can_access_table(user, table):
            return Response(
                {"detail": "You do not have access to this table"},
                status=status.HTTP_403_FORBIDDEN,
            )

        code_digest = hashlib.sha256(code.encode("utf-8")).hexdigest()
        if not cache.add(f"excel_launch_used_{code_digest}", "1", timeout=EXCEL_LAUNCH_MAX_AGE + 60):
            return Response(
                {"detail": "This launch code has already been used"},
                status=status.HTTP_410_GONE,
            )

        refresh = RefreshToken.for_user(user)

        return Response(
            {
                "access_token": str(refresh.access_token),
                "refresh_token": str(refresh),
                "table_id": table.id,
                "table_name": table.name,
                "user": {
                    "id": user.id,
                    "username": user.username,
                    "email": user.email,
                },
            }
        )
