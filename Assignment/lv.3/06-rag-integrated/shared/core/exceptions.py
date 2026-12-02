class SharedException(Exception):
    def __init__(self, message: str, code: str = "BUSINESS_ERROR", status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


class ConfigurationError(SharedException):
    def __init__(self, message: str):
        super().__init__(message, "CONFIGURATION_ERROR", 503)


class ResourceNotFound(SharedException):
    def __init__(self, message: str):
        super().__init__(message, "NOT_FOUND", 404)
