package com.example.scailstudio

/** Setup completion reflects verified inputs and explicit optional decisions. */
data class CreationChecklistState(
    val mediaLoaded:Boolean,
    val maskTracked:Boolean,
    val maskReviewed:Boolean,
    val clipChoice:String,
    val referenceChoice:String,
    val faceChoice:String,
    val finishChoice:String
) {
    val checks:List<Pair<String,Boolean>> get() = listOf(
        "Media loaded" to mediaLoaded,
        "Person mask reviewed" to (maskTracked && maskReviewed),
        "Clip length chosen" to (clipChoice in listOf("full","trim")),
        "Reference confirmed" to (referenceChoice in listOf("original","guide")),
        "FaceForge choice saved" to (faceChoice in listOf("none","later","auto")),
        "Finishing choice saved" to (finishChoice in listOf("none","upscale"))
    )
    val completed:Int get()=checks.count{it.second}
    val ready:Boolean get()=checks.all{it.second}
    val missing:List<String> get()=checks.filterNot{it.second}.map{it.first}
}

/** Face editing controls belong to an unfinished raw artifact only. */
fun shouldShowResultFaceControls(faceArtifactId:String, faceOperationActive:Boolean, automaticAllFemale:Boolean):Boolean =
    faceArtifactId.isBlank() && !faceOperationActive && !automaticAllFemale
