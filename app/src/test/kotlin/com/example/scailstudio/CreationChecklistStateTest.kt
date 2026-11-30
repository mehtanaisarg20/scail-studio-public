package com.example.scailstudio
import org.junit.Assert.*
import org.junit.Test

class CreationChecklistStateTest {
    private fun ready()=CreationChecklistState(true,true,true,"full","original","none","none")
    @Test fun explicitNoneCompletesOptionalSteps(){assertTrue(ready().ready);assertEquals(6,ready().completed)}
    @Test fun unselectedOptionalStepsDoNotCountAsSkipped(){val s=ready().copy(faceChoice="",finishChoice="");assertFalse(s.ready);assertEquals(4,s.completed)}
    @Test fun generatedMaskStillNeedsReview(){assertFalse(ready().copy(maskReviewed=false).ready)}
    @Test fun reviewCannotReplaceTracking(){assertFalse(ready().copy(maskTracked=false).ready)}
    @Test fun pendingQwenDoesNotCompleteReference(){assertFalse(ready().copy(referenceChoice="pending").ready)}
    @Test fun changedMediaBlocksSubmission(){assertFalse(ready().copy(mediaLoaded=false).ready)}
    @Test fun chosenEnhancementAndDeferredFaceAreValidDecisions(){assertTrue(ready().copy(finishChoice="upscale",faceChoice="later",clipChoice="trim",referenceChoice="guide").ready)}
    @Test fun automaticFaceForgeIsAnExplicitCompleteChoice(){assertTrue(ready().copy(finishChoice="upscale",faceChoice="auto").ready)}
    @Test fun completedFaceForgeHidesRedundantFaceTools(){assertFalse(shouldShowResultFaceControls("face-artifact",false,false))}
    @Test fun activeFaceForgeHidesOptionalRescanAndSecondSwap(){assertFalse(shouldShowResultFaceControls("",true,false))}
    @Test fun allFemaleAutomaticRouteDoesNotOfferPerFaceSelection(){assertFalse(shouldShowResultFaceControls("",false,true))}
    @Test fun unfinishedRawResultKeepsOptionalFaceForgeTools(){assertTrue(shouldShowResultFaceControls("",false,false))}
    @Test fun standaloneCreationCompletionDoesNotEndRenderPipeline(){
        listOf("track","mask_preview","qwen","reference_prepare").forEach { assertTrue(isStandaloneCreationJob(it)) }
        listOf("render","face_scan","finish","").forEach { assertFalse(isStandaloneCreationJob(it)) }
    }
    @Test fun staleReferencePreparationRecoversOnlyForChangedOriginalPhoto(){
        assertTrue(shouldAutoReprepareChangedOriginal("original","old-photo","new-photo",4,false))
        assertFalse(shouldAutoReprepareChangedOriginal("original","same-photo","same-photo",4,false))
        assertFalse(shouldAutoReprepareChangedOriginal("guide","old-guide","new-guide",4,false))
        assertFalse(shouldAutoReprepareChangedOriginal("original","old-photo","new-photo",3,false))
        assertFalse(shouldAutoReprepareChangedOriginal("original","old-photo","new-photo",4,true))
    }
    @Test fun mediaUploadStartsAfterStagingAndReplacementConfirmation(){
        assertTrue(shouldAutoStartMediaUpload(true,false,true,false,"ready"))
        assertFalse(shouldAutoStartMediaUpload(true,true,false,false,"staging"))
        assertFalse(shouldAutoStartMediaUpload(true,false,true,true,"ready"))
        assertFalse(shouldAutoStartMediaUpload(true,false,true,false,"failed"))
    }
    @Test fun mediaUploadCallbacksAreBoundToProjectAndSelectionRevision(){
        assertTrue(mediaUploadIntentIsCurrent("project-a","project-a","revision-a","revision-a"))
        assertFalse(mediaUploadIntentIsCurrent("project-b","project-a","revision-a","revision-a"))
        assertFalse(mediaUploadIntentIsCurrent("project-a","project-a","revision-b","revision-a"))
    }
    @Test fun continueRequiresBothConfirmedPcAssetsAndNoPendingReplacement(){
        assertTrue(canContinueMediaSetup(true,true,false,false,false,false,false,false))
        assertFalse(canContinueMediaSetup(true,true,true,false,false,false,false,false))
        assertFalse(canContinueMediaSetup(true,true,false,false,false,false,true,false))
        assertFalse(canContinueMediaSetup(true,false,false,false,false,false,false,false))
    }
    @Test fun uploadedReferenceCacheVersionInvalidatesEncryptedPreviewPayloads(){
        assertEquals("uploaded-reference-v2:abc123",uploadedReferenceCacheKey("abc123"))
        assertEquals("uploaded-reference-v2:unknown",uploadedReferenceCacheKey(""))
    }
}
