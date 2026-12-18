"""
Custom WebSocket middleware for JWT authentication in Django Channels.
"""

import logging
from urllib.parse import parse_qs

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser

from channels.auth import AuthMiddlewareStack
from channels.db import database_sync_to_async
from channels.middleware import BaseMiddleware
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.tokens import UntypedToken

from ccc.device_token.model import DeviceToken

User = get_user_model()
logger = logging.getLogger(__name__)


def _get_user_from_device_token(token_string):
    """Get active user from a DeviceToken."""
    try:
        token = DeviceToken.objects.select_related("user").get(
            token=token_string, enabled=True, user__is_active=True
        )
    except DeviceToken.DoesNotExist:
        return None
    if token.is_expired():
        return None
    return token.user


@database_sync_to_async
def get_user_from_token(token_string):
    """
    Get user from a JWT access token, falling back to a DeviceToken.
    """
    try:
        # Validate the token
        UntypedToken(token_string)

        # Get user from token
        from rest_framework_simplejwt.authentication import JWTAuthentication

        jwt_auth = JWTAuthentication()
        validated_token = jwt_auth.get_validated_token(token_string)
        user = jwt_auth.get_user(validated_token)

        return user
    except (InvalidToken, TokenError, User.DoesNotExist) as e:
        device_user = _get_user_from_device_token(token_string)
        if device_user is not None:
            return device_user
        logger.warning(f"WebSocket JWT authentication failed: {e}")
        return AnonymousUser()


class JWTAuthMiddleware(BaseMiddleware):
    """
    Custom JWT authentication middleware for WebSocket connections.

    Supports authentication via:
    1. Query parameter: ?token=<jwt_token>
    2. Subprotocol header: Sec-WebSocket-Protocol with token
    """

    async def __call__(self, scope, receive, send):
        # Only authenticate WebSocket connections
        if scope["type"] != "websocket":
            return await super().__call__(scope, receive, send)

        # Try to get token from query parameters first
        query_params = parse_qs(scope.get("query_string", b"").decode())
        token = query_params.get("token", [None])[0]

        # If no token in query params, try subprotocols
        if not token and "subprotocols" in scope:
            for subprotocol in scope["subprotocols"]:
                if subprotocol.startswith("access_token."):
                    token = subprotocol.replace("access_token.", "")
                    break

        # Authenticate user
        if token:
            scope["user"] = await get_user_from_token(token)
            if scope["user"].is_authenticated:
                logger.info(f"WebSocket authenticated user: {scope['user'].username}")
            else:
                logger.warning("WebSocket authentication failed - invalid token")
        else:
            scope["user"] = AnonymousUser()
            logger.warning("WebSocket authentication failed - no token provided")

        return await super().__call__(scope, receive, send)


def JWTAuthMiddlewareStack(inner):
    """
    Convenience function to create the full middleware stack with JWT auth.
    """
    return JWTAuthMiddleware(AuthMiddlewareStack(inner))


class DemoModeMiddleware:
    """
    Middleware to enforce demo mode restrictions:
    1. Only allow the demo user to authenticate
    2. Block transcription-related endpoints
    3. Reject requests from non-demo users
    """

    def __init__(self, get_response):
        """Initialize the middleware with the get_response callable."""
        self.get_response = get_response

    def __call__(self, request):
        from django.conf import settings
        from django.http import JsonResponse

        if not settings.DEMO_MODE:
            return self.get_response(request)

        if (
            request.path.startswith("/admin/")
            or request.path.startswith("/static/")
            or request.path.startswith("/media/")
        ):
            return self.get_response(request)

        if request.path.startswith("/api/v1/auth/"):
            return self.get_response(request)

        user = request.user if request.user.is_authenticated else self._resolve_api_user(request)
        if user is not None and user.is_authenticated:
            if user.username != settings.DEMO_USER_USERNAME:
                return JsonResponse(
                    {
                        "detail": "Demo mode is active. Only the demo user can access this application.",
                        "demo_mode": True,
                    },
                    status=403,
                )

        transcription_paths = ["/api/v1/transcribe", "transcribe_tasks", "transcription", "whisper"]

        for path_fragment in transcription_paths:
            if path_fragment in request.path.lower():
                return JsonResponse(
                    {"detail": "Transcription features are disabled in demo mode.", "demo_mode": True}, status=403
                )

        response = self.get_response(request)
        response["X-Demo-Mode"] = "true"
        return response

    @staticmethod
    def _resolve_api_user(request):
        """Resolve JWT or DeviceToken users before DRF view dispatch so DemoModeMiddleware cannot be bypassed."""
        from rest_framework.exceptions import APIException
        from rest_framework_simplejwt.authentication import JWTAuthentication

        from ccc.device_token.auth import DeviceTokenAuthentication

        for authenticator in (DeviceTokenAuthentication(), JWTAuthentication()):
            try:
                result = authenticator.authenticate(request)
            except APIException:
                return None
            if result is not None:
                return result[0]
        return None
