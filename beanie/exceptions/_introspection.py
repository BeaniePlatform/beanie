"""The errors of the area `introspection`."""

from beanie.exceptions._core import UsageError


class IntrospectionError(UsageError):
    """Base class for errors raised by `beanie.platform.introspection`."""

    beanie_code = "introspection"


class SampleOptionsError(IntrospectionError):
    """The options of a sample or of a read are wrong."""

    beanie_code = "sample_options"


class IRError(IntrospectionError):
    """A schema document is malformed and cannot be loaded."""

    beanie_code = "ir"


class IRVersionError(IRError):
    """A schema document was written by a newer, unsupported IR version."""

    beanie_code = "ir_version"


class ModelDescriptionError(IntrospectionError):
    """The models cannot be described as data: a class that is not a Beanie
    document, or two classes with one name."""

    beanie_code = "model_description"


class ModelImportError(IntrospectionError):
    """The modules cannot be imported; the words are for the person."""

    beanie_code = "model_import"


class GenerationError(IntrospectionError):
    """Source code generated from a schema is not valid Python."""

    beanie_code = "generation"
