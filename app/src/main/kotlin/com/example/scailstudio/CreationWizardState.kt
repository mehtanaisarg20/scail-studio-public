package com.example.scailstudio

import java.nio.charset.StandardCharsets
import java.security.MessageDigest

internal data class FrameProgress(val action: String, val current: Int, val total: Int)

internal fun parseFrameProgress(message: String): FrameProgress? {
    val match = Regex("(Tracking frame|Saving person mask)\\s+(\\d+)\\s+of\\s+(\\d+)", RegexOption.IGNORE_CASE).find(message)
        ?: return null
    val current = match.groupValues[2].toIntOrNull() ?: return null
    val total = match.groupValues[3].toIntOrNull() ?: return null
    if (current <= 0 || total <= 0 || current > total) return null
    return FrameProgress(if (match.groupValues[1].startsWith("Saving", true)) "Saving mask" else "Tracking", current, total)
}

internal fun parseMeasuredProgress(message:String):FrameProgress? {
    parseFrameProgress(message)?.let { return it }
    val sampling=Regex("Window\\s+(\\d+)/(\\d+)\\s*·\\s*Step\\s+(\\d+)/(\\d+)",RegexOption.IGNORE_CASE).find(message)
    if(sampling!=null) {
        val (window,windows,step,steps)=sampling.destructured.toList().mapNotNull { it.toIntOrNull() }.takeIf { it.size==4 } ?: return null
        if(window in 1..windows && step in 1..steps) return FrameProgress("Sampling step",(window-1)*steps+step,windows*steps)
    }
    val guide=Regex("Qwen step\\s+(\\d+)\\s+of\\s+(\\d+)",RegexOption.IGNORE_CASE).find(message)
    if(guide!=null) {
        val current=guide.groupValues[1].toIntOrNull() ?: return null
        val total=guide.groupValues[2].toIntOrNull() ?: return null
        if(current in 1..total) return FrameProgress("Qwen step",current,total)
    }
    return null
}

internal fun withoutEmbeddedEta(message:String):String = message.replace(Regex("\\s*·\\s*~[^·]*remaining",RegexOption.IGNORE_CASE),"")

internal fun readableJobStage(stage: String): String = when (stage.trim().lowercase().replace('_', '-')) {
    "starting", "preparing", "preparing-control", "preparing-video" -> "Preparing selected clip"
    "loading-backend" -> "Preparing SAM3"
    "waiting-for-gpu" -> "Waiting for PC GPU"
    "loading-model" -> "Loading SAM3 model"
    "starting-session" -> "Starting SAM3 tracking"
    "tracking-forward", "tracking-backward" -> "Tracking selected person"
    "mask-export" -> "Saving reviewed mask"
    "complete" -> "Mask ready"
    "failed" -> "Needs attention"
    else -> stage.trim().replace('_', ' ').replace('-', ' ').replaceFirstChar { it.uppercase() }
}

internal fun estimateFrameRemainingSeconds(current: Int, total: Int, previous: Int, elapsedSeconds: Double): Long? {
    if (current <= previous || total < current || elapsedSeconds <= 0.0) return null
    val framesPerSecond = (current - previous) / elapsedSeconds
    if (framesPerSecond <= 0.0) return null
    return ((total - current) / framesPerSecond).toLong().coerceAtLeast(0)
}

internal fun measuredEtaIsFresh(lastProgressMs:Long, nowMs:Long, staleAfterMs:Long=45_000L):Boolean =
    lastProgressMs>0 && nowMs>=lastProgressMs && nowMs-lastProgressMs<staleAfterMs

internal fun shouldRestoreRemoteMaskPoints(localSelectionDirty: Boolean): Boolean = !localSelectionDirty

internal fun setupDraftKey(projectId:String, videoRevision:String):String =
    "setup:$projectId:video:$videoRevision"

internal fun uploadedReferenceCacheKey(referenceSha256:String):String =
    // v2 invalidates cached encrypted-container responses from companions that
    // returned the at-rest original bytes instead of the decoded preview.
    "uploaded-reference-v2:${referenceSha256.ifBlank { "unknown" }}"

internal fun videoFrameCacheKey(videoRevision:String, frame:Int):String =
    "frame:${videoRevision.ifBlank { "unknown" }}:${frame.coerceAtLeast(0)}"

internal fun maskFrameMatchesVideo(frameVideoRevision:String, currentVideoRevision:String):Boolean =
    frameVideoRevision.isNotBlank() && currentVideoRevision.isNotBlank() && frameVideoRevision==currentVideoRevision

internal fun videoDraftChanged(previousRevision:String, nextRevision:String):Boolean =
    previousRevision.isNotBlank() && nextRevision.isNotBlank() && previousRevision!=nextRevision

/** A stale queued original-photo preparation is safe to resubmit only after the current photo changed. */
internal fun shouldAutoReprepareChangedOriginal(
    route:String,
    submittedSha:String,
    currentSha:String,
    step:Int,
    alreadyRecovered:Boolean
):Boolean = route=="original" && step==4 && submittedSha.isNotBlank() && currentSha.isNotBlank() &&
    submittedSha!=currentSha && !alreadyRecovered

internal data class MediaUploadPlan(val reference:Boolean, val video:Boolean)

internal enum class MediaRole { REFERENCE, VIDEO, BOTH }

internal fun mediaUploadPlan(
    existingProject:Boolean,
    referencePending:Boolean,
    videoPending:Boolean,
    referenceAvailable:Boolean,
    videoAvailable:Boolean,
    onlyRole:MediaRole?=null
):MediaUploadPlan {
    val plan=MediaUploadPlan(
        referencePending || (!existingProject && referenceAvailable),
        videoPending || (!existingProject && videoAvailable)
    )
    return when(onlyRole) {
        MediaRole.REFERENCE -> MediaUploadPlan(plan.reference,false)
        MediaRole.VIDEO -> MediaUploadPlan(false,plan.video)
        MediaRole.BOTH, null -> plan
    }
}

/** A stale role flag must not make an old, already-uploaded file look pending. */
internal fun pendingMediaSelectionIsValid(pending:Boolean, selectedUri:String, legacyDraft:Boolean=false):Boolean =
    selectedUri.isNotBlank() && (pending || legacyDraft)

internal fun shouldAutoStartMediaUpload(
    pending:Boolean,
    staging:Boolean,
    stagedFileReady:Boolean,
    replacementConfirmationRequired:Boolean,
    transferState:String
):Boolean = pending && !staging && stagedFileReady && !replacementConfirmationRequired && transferState=="ready"

internal fun mediaUploadIntentIsCurrent(selectedProjectId:String,operationProjectId:String,selectedRevision:String,operationRevision:String):Boolean =
    selectedProjectId.isNotBlank() && selectedProjectId==operationProjectId && selectedRevision.isNotBlank() && selectedRevision==operationRevision

internal fun canContinueMediaSetup(
    referenceSaved:Boolean,videoSaved:Boolean,referencePending:Boolean,videoPending:Boolean,
    referenceStaging:Boolean,videoStaging:Boolean,referenceConfirmation:Boolean,videoConfirmation:Boolean
):Boolean = referenceSaved && videoSaved && !referencePending && !videoPending && !referenceStaging && !videoStaging &&
    !referenceConfirmation && !videoConfirmation

internal fun shouldResumeConnectionWatch(endpoint:String,token:String,enabled:Boolean,manuallyStopped:Boolean,state:String,lastCheckMs:Long,nowMs:Long,staleAfterMs:Long=45_000L):Boolean {
    if(endpoint.isBlank() || token.isBlank() || manuallyStopped) return false
    val stale=lastCheckMs<=0L || nowMs<lastCheckMs || nowMs-lastCheckMs>=staleAfterMs
    return !enabled || state=="paused_timeout" || stale
}

internal fun mediaReplacementLandingStep(plan:MediaUploadPlan, mediaReady:Boolean):Int = when {
    !mediaReady -> 1
    plan.video -> 2
    plan.reference -> 4
    else -> 1
}

internal fun shouldRestorePendingGuide(
    hasGuide: Boolean,
    guideMediaRevision: String,
    currentMediaRevision: String,
    guideChoice: String,
    routeChoicePending: Boolean = false
): Boolean = !routeChoicePending && hasGuide && guideMediaRevision.isNotBlank() && guideMediaRevision == currentMediaRevision && guideChoice.isBlank()

internal fun isCreationReferenceRouteSelected(
    route: String,
    routeChoicePending: Boolean,
    showQwen: Boolean,
    preparedRoute: String,
    approvedRoute: String
): Boolean {
    val selected=when {
        routeChoicePending -> if(showQwen) "guide" else "original"
        approvedRoute in listOf("original","guide") -> approvedRoute
        preparedRoute in listOf("original","guide") -> preparedRoute
        else -> if(showQwen) "guide" else "original"
    }
    return route==selected
}

internal fun resultDownloadFileName(projectId: String, kind: String, artifactPath: String): String {
    val project = projectId.filter { it.isLetterOrDigit() || it == '-' || it == '_' }.ifBlank { "result" }
    val artifact = MessageDigest.getInstance("SHA-256")
        .digest(artifactPath.toByteArray(StandardCharsets.UTF_8))
        .take(10).joinToString("") { "%02x".format(it) }
    return "${project}_${kind}_$artifact.mp4"
}

internal fun canAdvanceCreationStep(
    step: Int,
    mediaReady: Boolean,
    clipChoice: String,
    maskConfirmed: Boolean,
    maskAttached: Boolean,
    referenceChoice: String,
    referenceApproved: Boolean,
    faceChoice: String,
    finishingChoice: String
): Boolean = when (step) {
    1 -> mediaReady
    2 -> clipChoice in setOf("full", "trim")
    3 -> maskConfirmed && maskAttached
    4 -> referenceChoice in setOf("original", "guide") && referenceApproved
    5 -> faceChoice in setOf("none", "later", "auto") && finishingChoice in setOf("none", "upscale")
    else -> false
}
