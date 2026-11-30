package com.example.scailstudio

import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.lifecycle.ViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject

/** Screen-independent operation state; durable media/job state remains on the companion. */
internal class StudioWorkflowViewModel : ViewModel() {
    val actionError = mutableStateOf("")
    val resultBusy = mutableStateMapOf<String, Boolean>()
    val resultMessages = mutableStateMapOf<String, String>()
}

/** Keeps companion requests off the UI thread and captures one endpoint/token pair. */
internal class StudioRepository(private val endpoint:String, private val token:String) {
    suspend fun json(method:String,route:String,payload:JSONObject?=null,extra:Map<String,String> = emptyMap()):JSONObject =
        withContext(Dispatchers.IO) { StudioApi.json(endpoint,token,method,route,payload,extra) }
}
