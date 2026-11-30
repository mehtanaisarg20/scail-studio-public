package com.example.scailstudio

import org.junit.Assert.assertFalse
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class CreationWizardStateTest {
    private fun ready(step: Int, clip: String = "full", mask: Boolean = true, attached: Boolean = true,
                      reference: String = "original", approved: Boolean = true,
                      face: String = "none", finish: String = "none") =
        canAdvanceCreationStep(step, true, clip, mask, attached, reference, approved, face, finish)

    @Test fun everyOptionalNoneChoiceIsComplete() { assertTrue(ready(2));assertTrue(ready(5)) }
    @Test fun automaticFaceForgeCanBeUsedWithOrWithoutUpscaling() { assertTrue(ready(5,face="auto",finish="upscale"));assertTrue(ready(5,face="auto",finish="none")) }
    @Test fun missingMediaBlocksFirstStep() { assertFalse(canAdvanceCreationStep(1,false,"",false,false,"",false,"","")) }
    @Test fun missingClipChoiceBlocksSecondStep() { assertFalse(ready(2,"")) }
    @Test fun reviewedMaskMustBeSentForCurrentClip() { assertFalse(ready(3,mask=true,attached=false));assertFalse(ready(3,mask=false,attached=true)) }
    @Test fun referenceRequiresExplicitApproval() { assertFalse(ready(4,reference="",approved=false));assertFalse(ready(4,reference="guide",approved=false)) }
    @Test fun bothFinishingDecisionsMustBeExplicit() { assertFalse(ready(5,face="",finish="none"));assertFalse(ready(5,face="none",finish="")) }
    @Test fun reviewScreenHasNoNextStep() { assertFalse(ready(6)) }
    @Test fun companionRefreshPreservesUnsentMaskDots() {
        assertFalse(shouldRestoreRemoteMaskPoints(localSelectionDirty = true))
        assertTrue(shouldRestoreRemoteMaskPoints(localSelectionDirty = false))
    }
    @Test fun setupDraftFollowsVideoRevisionSoReferenceReplacementKeepsMaskChecks() {
        val before=setupDraftKey("project-1","video-a")
        val afterReferenceChange=setupDraftKey("project-1","video-a")
        val afterVideoChange=setupDraftKey("project-1","video-b")
        assertEquals(before,afterReferenceChange)
        assertNotEquals(before,afterVideoChange)
    }
    @Test fun mediaPreviewCacheIdentityChangesWithItsSourceRevision() {
        assertNotEquals(uploadedReferenceCacheKey("ref-a"),uploadedReferenceCacheKey("ref-b"))
        assertNotEquals(videoFrameCacheKey("video-a",0),videoFrameCacheKey("video-b",0))
        assertNotEquals(videoFrameCacheKey("video-a",0),videoFrameCacheKey("video-a",1))
    }
    @Test fun sourcePreviewCacheKeysChangeWhenTheirMediaChanges() {
        assertNotEquals(uploadedReferenceCacheKey("ref-a"),uploadedReferenceCacheKey("ref-b"))
        assertNotEquals(videoFrameCacheKey("video-a",0),videoFrameCacheKey("video-b",0))
        assertNotEquals(videoFrameCacheKey("video-a",0),videoFrameCacheKey("video-a",1))
    }
    @Test fun maskEditingRejectsFramesFromPreviousVideos() {
        assertTrue(maskFrameMatchesVideo("video-a","video-a"))
        assertFalse(maskFrameMatchesVideo("video-a","video-b"))
        assertFalse(maskFrameMatchesVideo("","video-a"))
    }
    @Test fun replacingVideoResetsItsClipAndMaskDraftButInitialLoadDoesNot() {
        assertTrue(videoDraftChanged("video-a","video-b"))
        assertFalse(videoDraftChanged("","video-a"))
        assertFalse(videoDraftChanged("video-a","video-a"))
    }
    @Test fun replacingOneMediaUploadsOnlyThatMediaAndReturnsToItsReviewStep() {
        val referenceOnly=mediaUploadPlan(true,true,false,true,true)
        assertEquals(MediaUploadPlan(reference=true,video=false),referenceOnly)
        assertEquals(4,mediaReplacementLandingStep(referenceOnly,mediaReady=true))
        val videoOnly=mediaUploadPlan(true,false,true,true,true)
        assertEquals(MediaUploadPlan(reference=false,video=true),videoOnly)
        assertEquals(2,mediaReplacementLandingStep(videoOnly,mediaReady=true))
        assertEquals(MediaUploadPlan(true,true),mediaUploadPlan(false,false,false,true,true))
        assertEquals(MediaUploadPlan(true,false),mediaUploadPlan(false,true,false,true,false,MediaRole.REFERENCE))
        assertEquals(MediaUploadPlan(false,true),mediaUploadPlan(false,false,true,false,true,MediaRole.VIDEO))
    }
    @Test fun explicitReplacementRoleCannotUploadTheOtherPendingMedia() {
        assertEquals(MediaUploadPlan(true,false),mediaUploadPlan(true,true,true,true,true,MediaRole.REFERENCE))
        assertEquals(MediaUploadPlan(false,true),mediaUploadPlan(true,true,true,true,true,MediaRole.VIDEO))
        assertEquals(MediaUploadPlan(false,false),mediaUploadPlan(true,false,false,true,true,MediaRole.BOTH))
    }
    @Test fun stalePendingFlagWithoutThatRolesUriIsDiscarded() {
        assertFalse(pendingMediaSelectionIsValid(pending=true,selectedUri=""))
        assertTrue(pendingMediaSelectionIsValid(pending=true,selectedUri="content://photo/item"))
        assertTrue(pendingMediaSelectionIsValid(pending=false,selectedUri="content://photo/item",legacyDraft=true))
        assertFalse(pendingMediaSelectionIsValid(pending=false,selectedUri="" ,legacyDraft=true))
    }
    @Test fun backgroundConnectionMonitorRestartsWhenMissingStaleOrSystemPaused() {
        assertTrue(shouldResumeConnectionWatch("https://pc","token",enabled=false,manuallyStopped=false,state="stopped",lastCheckMs=0,nowMs=1000))
        assertTrue(shouldResumeConnectionWatch("https://pc","token",enabled=true,manuallyStopped=false,state="paused_timeout",lastCheckMs=1000,nowMs=2000))
        assertTrue(shouldResumeConnectionWatch("https://pc","token",enabled=true,manuallyStopped=false,state="connected",lastCheckMs=1000,nowMs=47000))
        assertFalse(shouldResumeConnectionWatch("https://pc","token",enabled=true,manuallyStopped=false,state="connected",lastCheckMs=1000,nowMs=2000))
        assertFalse(shouldResumeConnectionWatch("https://pc","token",enabled=true,manuallyStopped=true,state="connected",lastCheckMs=0,nowMs=1000))
        assertFalse(shouldResumeConnectionWatch("","token",enabled=false,manuallyStopped=false,state="",lastCheckMs=0,nowMs=1000))
    }
    @Test fun completedGuideRestoresReviewOnlyForCurrentUnapprovedMedia() {
        assertTrue(shouldRestorePendingGuide(true,"revision-a","revision-a",""))
        assertFalse(shouldRestorePendingGuide(false,"revision-a","revision-a",""))
        assertFalse(shouldRestorePendingGuide(true,"revision-old","revision-a",""))
        assertFalse(shouldRestorePendingGuide(true,"revision-a","revision-a","original"))
        assertFalse(shouldRestorePendingGuide(true,"revision-a","revision-a","",routeChoicePending=true))
    }
    @Test fun explicitOriginalRouteWinsOverAnExistingQwenGuide() {
        assertTrue(isCreationReferenceRouteSelected("original",true,false,"guide",""))
        assertFalse(isCreationReferenceRouteSelected("guide",true,false,"guide",""))
        assertTrue(isCreationReferenceRouteSelected("guide",true,true,"original",""))
        assertTrue(isCreationReferenceRouteSelected("original",false,false,"original","original"))
    }
    @Test fun rerenderedArtifactsNeverReuseThePreviousDownloadFile() {
        val first=resultDownloadFileName("project-1","raw","G:\\results\\run-one.mp4")
        val second=resultDownloadFileName("project-1","raw","G:\\results\\run-two.mp4")
        assertEquals(first,resultDownloadFileName("project-1","raw","G:\\results\\run-one.mp4"))
        assertNotEquals(first,second)
        assertNotEquals(first,resultDownloadFileName("project-1","upscaled","G:\\results\\run-one.mp4"))
    }
    @Test fun maskProgressShowsRealFrameCountAndMeasuredEta() {
        assertEquals(FrameProgress("Tracking", 13, 113), parseFrameProgress("Tracking frame 13 of 113"))
        assertEquals(FrameProgress("Saving mask", 81, 113), parseFrameProgress("Saving person mask 81 of 113"))
        assertNull(parseFrameProgress("Loading the SAM3 tracking model"))
        assertEquals(50L, estimateFrameRemainingSeconds(current=50,total=100,previous=30,elapsedSeconds=20.0))
        assertNull(estimateFrameRemainingSeconds(current=30,total=100,previous=30,elapsedSeconds=20.0))
    }
    @Test fun heartbeatWithoutMeasuredProgressCannotKeepAnOldEtaFresh() {
        assertTrue(measuredEtaIsFresh(lastProgressMs=1000,nowMs=45999))
        assertFalse(measuredEtaIsFresh(lastProgressMs=1000,nowMs=46000))
        assertFalse(measuredEtaIsFresh(lastProgressMs=0,nowMs=5000))
        assertFalse(measuredEtaIsFresh(lastProgressMs=5000,nowMs=1000))
    }
    @Test fun samplingAndGuideEtaUseActualStageSteps() {
        assertEquals(FrameProgress("Sampling step",10,16),parseMeasuredProgress("Window 2/2 · Step 2/8 · avg 3s/step · ~18s remaining"))
        assertEquals(FrameProgress("Qwen step",3,8),parseMeasuredProgress("Qwen step 3 of 8"))
        assertNull(parseMeasuredProgress("Encoding image features"))
        assertEquals("Window 1/1 · Step 1/8 · avg 3s/step",withoutEmbeddedEta("Window 1/1 · Step 1/8 · avg 3s/step · ~21s remaining"))
    }
    @Test fun sam3StagesExplainWhatThePcIsDoing() {
        assertEquals("Preparing SAM3",readableJobStage("loading-backend"))
        assertEquals("Waiting for PC GPU",readableJobStage("waiting-for-gpu"))
        assertEquals("Loading SAM3 model",readableJobStage("loading-model"))
        assertEquals("Tracking selected person",readableJobStage("tracking-forward"))
        assertEquals("Saving reviewed mask",readableJobStage("mask-export"))
    }
}
