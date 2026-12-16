from whitenoise.storage import CompressedManifestStaticFilesStorage


class ForgivingManifestStaticFilesStorage(CompressedManifestStaticFilesStorage):
    """
    WhiteNoise's hashed storage, but a {% static %} reference to a file that is missing from the
    collected folder falls back to the plain URL (a harmless 404 for that one file) instead of
    raising ValueError and taking the whole page down with a 500.
    """

    def stored_name(self, name):
        try:
            return super().stored_name(name)
        except ValueError:
            return name
