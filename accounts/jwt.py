from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView

from .models import AccountStatus, UserRole


class VerifiedTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Issue API tokens only to active, email-verified accounts."""

    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token["role"] = user.role
        token["account_code"] = user.account_code or ""
        return token

    def validate(self, attrs):
        data = super().validate(attrs)
        if not self.user.is_email_verified:
            raise AuthenticationFailed("Verify your email before requesting an access token.")
        if self.user.status != AccountStatus.ACTIVE:
            raise AuthenticationFailed("This account is not active.")
        if self.user.role == UserRole.WRITER and self.user.profile.two_factor_enabled:
            # The API token endpoint has no matching challenge protocol. Do
            # not let it silently bypass a writer's chosen second factor.
            raise AuthenticationFailed("Use the web sign-in to complete two-factor authentication before accessing writer services.")
        return data


class VerifiedTokenObtainPairView(TokenObtainPairView):
    serializer_class = VerifiedTokenObtainPairSerializer
