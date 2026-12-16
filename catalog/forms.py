from pathlib import Path

from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator


class ProfilePictureUploadForm(forms.Form):
    MAX_SIZE = 5 * 1024 * 1024
    MAX_DIMENSION = 4096

    image = forms.ImageField(
        validators=[FileExtensionValidator(["jpg", "jpeg", "png", "webp"])],
    )

    def clean_image(self):
        image = self.cleaned_data["image"]
        if image.size > self.MAX_SIZE:
            raise ValidationError("Choose an image smaller than 5 MB.")
        expected_extensions = {
            "JPEG": {".jpg", ".jpeg"},
            "PNG": {".png"},
            "WEBP": {".webp"},
        }
        extension = Path(image.name).suffix.lower()
        if extension not in expected_extensions.get(image.image.format, set()):
            raise ValidationError("The file extension must match the image format.")
        if image.image.width > self.MAX_DIMENSION or image.image.height > self.MAX_DIMENSION:
            raise ValidationError("Image dimensions must be 4096 x 4096 pixels or smaller.")
        return image
