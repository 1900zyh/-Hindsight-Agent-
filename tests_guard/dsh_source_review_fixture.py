"""Explicit scripted semantic reviewer. No provider client or network."""
async def create_reviewer(sources,options,*,is_authorized):
    from memory_guard.source_review import SourceMappingReviewer
    async def model(request):
        # This is a disclosed fixture judgment, never measured model quality.
        text=request['candidate']['text']
        return dict(verdict='supported' if text in ('The driver version is 6.','The driver version is 7.') else 'unknown')
    return SourceMappingReviewer(sources,model,reviewer_version='scripted-review1',
        rules_version='scripted-rules1',is_authorized=is_authorized)
