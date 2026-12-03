"""Exceptions shared by the host and installed pipeline plugins."""


class ExtractionError(RuntimeError):
    pass


class LessonNotFound(ExtractionError):
    pass


class PipelineConflict(ExtractionError):
    pass


class SummarySourceMissing(PipelineConflict):
    pass


class SummarySourceChanged(PipelineConflict):
    pass
