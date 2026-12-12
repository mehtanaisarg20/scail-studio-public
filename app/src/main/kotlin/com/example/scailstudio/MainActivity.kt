package com.example.scailstudio

import android.content.Context
import android.net.Uri
import android.content.Intent
import android.os.Bundle
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.rememberTransformableState
import androidx.compose.foundation.gestures.transformable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.progressBarRangeInfo
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.snapshots.SnapshotStateList
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.viewmodel.compose.viewModel
import com.example.scailstudio.ui.theme.SCAILStudioTheme
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlin.math.roundToInt
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.InputStream
import java.net.InetSocketAddress
import java.net.HttpURLConnection
import java.net.Socket
import java.net.UnknownHostException
import java.net.URL
import java.net.URLEncoder
import java.security.KeyStore
import java.security.MessageDigest
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLParameters
import javax.net.ssl.SSLPeerUnverifiedException
import javax.net.ssl.SSLSocket
import javax.net.ssl.SSLSocketFactory
import java.util.UUID

private data class FaceCandidate(val candidateId:String,val slotId:Int,val frameNumber:Int,val timestampSeconds:Double,val confidence:Double,val bitmap:android.graphics.Bitmap)
private data class RecoveryGuide(val title:String,val steps:List<String>,val action:String)
private class StudioApiException(message:String,val recoveryGuide:RecoveryGuide):IllegalStateException(message)

@Composable
private fun MediaUploadCard(
  title:String, role:String, saved:Boolean, savedPreview:android.graphics.Bitmap?, pendingPreview:android.graphics.Bitmap?,
  savedName:String, pendingName:String, savedBytes:Long, pendingBytes:Long, state:String, pending:Boolean,
  replaceConfirmation:Boolean, transferBytes:Long, transferTotal:Long, previewUnavailable:Boolean,
  videoWidth:Int=0,videoHeight:Int=0,durationMs:Long=0L,
  onChoose:()->Unit,onConfirmReplace:()->Unit,onKeepCurrent:()->Unit,onCancel:()->Unit,onRetry:()->Unit,
  onRetryPreview:()->Unit,
  onOpenPreview:(android.graphics.Bitmap,String)->Unit
) {
  val status=when {
    pending && replaceConfirmation && state=="staging" -> "Preparing replacement on this phone"
    pending && replaceConfirmation -> "Confirm replacement to upload"
    state=="staging" -> "Saving selected file on this phone"
    state=="queued" -> "Queued · waiting for the other upload"
    state=="waiting" -> "Reconnecting · upload will resume"
    state=="uploading" -> "Uploading to PC"
    state=="failed" -> "Upload failed · current PC file is unchanged"
    state=="canceled" -> "Upload canceled"
    saved && previewUnavailable -> "Saved on PC · preview unavailable"
    saved -> "Saved on PC"
    else -> "Choose a file to get started"
  }
  Card(Modifier.fillMaxWidth()) {
    Column(Modifier.padding(16.dp),verticalArrangement=Arrangement.spacedBy(10.dp)) {
      Row(verticalAlignment=Alignment.CenterVertically) {
        Text(title,Modifier.weight(1f),style=MaterialTheme.typography.titleMedium,fontWeight=FontWeight.SemiBold)
        Text(status,color=if(state in listOf("failed","canceled")) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary,
          style=MaterialTheme.typography.labelMedium)
      }
      if(pending && saved) {
        Row(horizontalArrangement=Arrangement.spacedBy(10.dp),modifier=Modifier.fillMaxWidth()) {
          Column(Modifier.weight(1f)) {
            Text("Current",style=MaterialTheme.typography.labelSmall)
            MediaPreview(savedPreview,"Current $title",savedName,savedBytes,Modifier.fillMaxWidth().height(130.dp),onOpenPreview)
          }
          Column(Modifier.weight(1f)) {
            Text("Replacement",style=MaterialTheme.typography.labelSmall)
            MediaPreview(pendingPreview,"Selected $title",pendingName,pendingBytes,Modifier.fillMaxWidth().height(130.dp),onOpenPreview)
          }
        }
        if(role=="video" && videoWidth>0 && videoHeight>0) Text("${videoWidth}×${videoHeight}${if(durationMs>0)" · ${formatMediaDuration(durationMs)}" else ""}",style=MaterialTheme.typography.bodySmall)
        Text("The current PC file stays in use until this replacement uploads successfully.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
      } else {
        val preview=if(pending && pendingPreview!=null) pendingPreview else savedPreview
        val shownName=if(pending) pendingName else savedName
        val shownBytes=if(pending) pendingBytes else savedBytes
        MediaPreview(preview,"$title preview",shownName,shownBytes,Modifier.fillMaxWidth().height(165.dp),onOpenPreview)
        if(role=="video" && videoWidth>0 && videoHeight>0) Text("${videoWidth}×${videoHeight}${if(durationMs>0)" · ${formatMediaDuration(durationMs)}" else ""}",style=MaterialTheme.typography.bodySmall)
      }
      if(state in listOf("uploading","queued","waiting","staging")) {
        if(state=="uploading" && transferTotal>0) {
          val fraction=(transferBytes.toFloat()/transferTotal).coerceIn(0f,1f)
          LinearProgressIndicator(progress={fraction},modifier=Modifier.fillMaxWidth())
          Text("${formatMediaBytes(transferBytes)} of ${formatMediaBytes(transferTotal)}",style=MaterialTheme.typography.bodySmall)
        } else if(state in listOf("staging","queued","waiting")) LinearProgressIndicator(modifier=Modifier.fillMaxWidth())
      }
      Row(horizontalArrangement=Arrangement.spacedBy(8.dp),modifier=Modifier.fillMaxWidth()) {
        when {
          pending && saved && replaceConfirmation -> {
            Button(onClick=onConfirmReplace,enabled=state!="staging",modifier=Modifier.weight(1f)){Text("Replace ${if(role=="reference")"photo" else "video"}")}
            TextButton(onClick=onKeepCurrent,modifier=Modifier.weight(1f)){Text("Keep current")}
          }
          pending && state in listOf("uploading","queued","waiting","staging") ->
            OutlinedButton(onClick=onCancel,modifier=Modifier.fillMaxWidth()){Text("Cancel upload")}
          pending && state in listOf("failed","canceled") -> {
            Button(onClick=onRetry,modifier=Modifier.weight(1f)){Text("Retry upload")}
            if(saved) TextButton(onClick=onKeepCurrent,modifier=Modifier.weight(1f)){Text("Keep current")}
          }
          pending -> OutlinedButton(onClick=onRetry,modifier=Modifier.fillMaxWidth()){Text("Upload now")}
          saved -> OutlinedButton(onClick=onChoose,modifier=Modifier.fillMaxWidth()){Text("Replace ${if(role=="reference")"photo" else "video"}")}
          else -> Button(onClick=onChoose,modifier=Modifier.fillMaxWidth()){Text("Choose ${if(role=="reference")"photo" else "video"}")}
        }
      }
      if(saved && !pending && previewUnavailable) TextButton(onClick=onRetryPreview,modifier=Modifier.fillMaxWidth()) { Text("Retry preview") }
    }
  }
}

@Composable
private fun MediaPreview(
  bitmap:android.graphics.Bitmap?,description:String,name:String,bytes:Long,modifier:Modifier,
  onOpenPreview:(android.graphics.Bitmap,String)->Unit
) {
  Box(modifier.clip(RoundedCornerShape(10.dp)).background(MaterialTheme.colorScheme.surfaceVariant)
    .clickable(enabled=bitmap!=null){bitmap?.let{onOpenPreview(it,description)}}
    .semantics { contentDescription="$description. ${name.ifBlank{"No file selected"}}. ${formatMediaBytes(bytes)}" },
    contentAlignment=Alignment.Center) {
    if(bitmap!=null) Image(bitmap.asImageBitmap(),description,Modifier.fillMaxSize(),contentScale=ContentScale.Fit)
    else Text(if(name.isNotBlank())name else "Preview appears here",style=MaterialTheme.typography.bodySmall)
  }
  if(name.isNotBlank()) Text(name,style=MaterialTheme.typography.bodyMedium,maxLines=1)
  if(bytes>0) Text(formatMediaBytes(bytes),style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
}

private fun recoveryGuideFor(message:String):RecoveryGuide {
  val text=message.lowercase()
  return when {
    "person selection changed after submission" in text -> RecoveryGuide(
      "The reviewed mask was rejected for a trimmed clip",
      listOf(
        "Confirm the app is connected to the updated PC companion; this build reuses your verified mask for trimmed clips.",
        "Open Jobs and retry this failed render once. Its submitted video, trim, selection, and verified mask are saved with the job.",
        "If it reports a missing or short mask, go to Create → Step 3, inspect the blue area, tap Send mask to render, and submit a new render.",
        "If it fails again, stop retrying and keep the job ID and PC traceback for support."
      ),"Retry the saved render after the companion is updated")
    "approved input changed while queued" in text || "approval does not match" in text || "media changed after" in text -> RecoveryGuide(
      "The saved inputs no longer match this request",
      listOf("Open the failed job and note which input it names: video, mask, or appearance reference.","Return to the named creation step and review the current preview and approval status.","Rebuild/send the mask only if Step 3 marks it stale; re-approve the reference only if Step 4 marks it stale.","Submit a new render after Review shows the current inputs as ready."),"Review the stale input, then submit a new render")
    "http 422" in text || "invalid_input" in text || "some required details are missing" in text -> RecoveryGuide(
      "A required choice or detail is missing",
      listOf("Read the field named in the error and return to that step.","Choose or approve the missing item; for FaceForge, choose only one identity route.","Confirm Review shows the intended media and options.","Submit once. If it repeats, keep the request ID and field details."),"Correct the named choice and submit once")
    "tracked person mask" in text || "mask does not align" in text || "mask could not be aligned" in text || "verified editor mask" in text || "different clip range" in text || "covers source frames" in text -> RecoveryGuide(
      "Rebuild and attach the mask for this clip",
      listOf("Open Create → Step 3 and confirm the video and trim range.","Tap Build person mask, wait for completion, then inspect the blue overlay.","Correct Include/Exclude marks and rebuild if the blue area is wrong.","Tap Send mask to render and wait for “Mask attached ✓”, then submit a new render."),"Rebuild and send the mask in Step 3")
    "face selection belongs" in text || "face detection" in text && ("changed" in text || "another" in text || "stale" in text) || "selected face track" in text || "face scan changed" in text -> RecoveryGuide(
      "This face choice belongs to another scan or render",
      listOf("Open Results and use the exact raw-render card you want to edit.","Tap Detect faces in this render and wait for the scan to finish.","Inspect its face thumbnails, select the intended person, then submit FaceForge. The choice locks when submitted.","If the scan is stale again, refresh Results and rescan that raw render."),"Rescan faces on the selected result")
    "faceforge" in text && ("offline" in text || "bridge" in text || "did not return" in text || "identity disappeared" in text) -> RecoveryGuide(
      "FaceForge is not ready to accept this job",
      listOf("On the PC, start/update FaceForge Bridge and wait until it reports ready.","Reconnect SCAIL Studio and refresh Results.","Confirm your chosen identity is listed; rescan the exact raw result if you are replacing one person.","Retry only the failed FaceForge stage."),"Reconnect FaceForge and retry the failed stage")
    "reference mask" in text || "image reference mask" in text || "extract the image reference mask" in text -> RecoveryGuide(
      "The approved appearance image has no usable person mask",
      listOf("Open Create → Step 4 and inspect the prepared image and mask overlay full screen.","Correct the subject mask or choose Preserve full photo, then prepare again.","Approve the exact image/mask pair and confirm it appears on Review.","Retry once. If it repeats, keep the job ID and PC traceback."),"Review and approve the prepared reference")
    "qwen" in text && ("guide" in text || "candidate" in text || "missing" in text) -> RecoveryGuide(
      "The Qwen guide is missing or out of date",
      listOf("Open Create → Step 4 and prepare a guide for the current media.","Wait until it is ready, select Qwen result, and inspect it full screen.","Approve that exact guide or choose Use original photo if the guide is wrong.","Check Review shows the same route and image before rendering."),"Prepare and review the guide in Step 4")
    "almost entirely black" in text || "mostly black" in text -> RecoveryGuide(
      "The render was rejected because it was nearly black",
      listOf("The blank attempt was not promoted as a valid result.","Check the approved reference and blue mask both contain the intended person.","Retry once with Original Quality, cache Off, and acceleration LoRA None.","If it fails again, stop repeated runs and retain the job ID and PC traceback."),"Review inputs, then retry once with Original Quality")
    "did not return a complete" in text || "frame count" in text || "frames at" in text || "temporal grid" in text || "requested frames" in text || "produced " in text -> RecoveryGuide(
      "The output did not contain all requested frames",
      listOf("Do not use the partial output; it was rejected before promotion.","Refresh Jobs and retry once so the current companion can apply temporal padding.","If it fails again, record expected and returned frame counts.","Do not change the trim just to clear the error; retain the job ID for diagnosis."),"Retry once, then keep the frame counts")
    "out of memory" in text || "ram allocator" in text || "cuda out of memory" in text || "wanvae" in text || "_generation_lock" in text -> RecoveryGuide(
      "The PC worker failed while starting or running the model",
      listOf("Do not retry while another GPU or model job is active.","Wait until the PC is idle, then reconnect and refresh Jobs.","Retry this failed stage once; keep the job ID and PC traceback if the same runtime error returns."),"Check PC worker health and retry once when idle")
    "http 413" in text || "2 gib" in text || "2 gibibytes" in text -> RecoveryGuide(
      "This upload is larger than the PC accepts",
      listOf("Choose a smaller or shorter copy of the file; the upload limit is 2 GiB.","If needed, trim or compress a copy on your phone, then upload it in Step 1.","Wait for the new preview and duration before continuing."),"Choose a smaller media file")
    "expired" in text || "http 410" in text -> RecoveryGuide(
      "The PC copy expired",
      listOf("Save any still-available result to your phone before its countdown ends.","Re-upload an expired input in Create → Step 1.","Rebuild/send the mask and re-approve the reference if they are marked stale.","Use the new result card for playback and downloads."),"Upload the expired media again")
    "pairing token" in text || "unauthorized" in text || "http 401" in text -> RecoveryGuide(
      "SCAIL Studio is not paired with this PC",
      listOf("Open Connect and verify the PC’s current private HTTPS or Wi-Fi address.","Enter the current pairing token from the PC and tap Save and connect.","Wait for PC connected, then retry the failed action once."),"Check Connect settings and pair again")
    "timeout" in text || "connection refused" in text || "could not connect" in text || "http 503" in text || "queue is not ready" in text -> RecoveryGuide(
      "The PC companion or job queue is unavailable",
      listOf("Confirm the PC is awake and connected through Tailscale or the same Wi-Fi.","Reconnect in Connect and wait for PC connected.","Open Jobs and refresh once; wait if another job is active.","Retry once and keep the request ID if it fails."),"Reconnect to the PC and refresh Jobs")
    "upload" in text && ("incomplete" in text || "chunk" in text || "empty" in text) -> RecoveryGuide(
      "The media upload did not finish",
      listOf("Return to Create → Step 1 and select the affected file again.","Tap Load reference and video and wait for both previews.","Check phone connectivity and PC storage if it stops again.","Retry once before continuing."),"Retry the upload in Step 1")
    else -> RecoveryGuide(
      "Preserve the error details before retrying",
      listOf("Confirm PC connected, then open Jobs and refresh once.","Read the failed stage and full error before retrying.","Follow any stage-specific guidance and retry only once.","If it repeats, send support the request/job ID and exact error text; never send the pairing token or media files."),"Refresh Jobs and retain the request ID")
  }
}

@Composable
private fun RecoveryGuideDialog(guide:RecoveryGuide?,onDismiss:()->Unit) {
  if(guide==null) return
  AlertDialog(onDismissRequest=onDismiss,title={Text(guide.title)},text={
    Column(verticalArrangement=Arrangement.spacedBy(9.dp)) {
      guide.steps.forEachIndexed { index,step ->
        Text("${index+1}. $step",style=MaterialTheme.typography.bodyMedium)
      }
      Text("Next action: ${guide.action}",fontWeight=FontWeight.SemiBold,color=MaterialTheme.colorScheme.primary)
    }
  },confirmButton={TextButton(onClick=onDismiss){Text("Close")}})
}

private suspend fun decodeStudioImage(bytes:ByteArray):android.graphics.Bitmap? = withContext(Dispatchers.IO) {
  android.graphics.BitmapFactory.decodeByteArray(bytes,0,bytes.size)
}

class MainActivity : ComponentActivity() {
  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)
    enableEdgeToEdge()
    setContent { SCAILStudioTheme { SCAILStudioApp() } }
  }
  override fun onNewIntent(intent: Intent) {
    super.onNewIntent(intent)
    setIntent(intent)
  }
}

private data class TapPoint(val frame: Int, val x: Float, val y: Float, val include: Boolean) {
  fun json() = JSONObject().put("frame", frame).put("x", x.toDouble()).put("y", y.toDouble()).put("label", if (include) 1 else 0)
}

internal object StudioApi {
  // Compatibility fallback for the original workstation only. New installations
  // use the setup-generated Tailscale DNS URL and ordinary certificate validation.
  private const val LEGACY_TAILNET_HOST = "example.invalid"
  private const val LEGACY_TAILNET_IPV4 = "192.0.2.1"
  private data class RawHttpResponse(val status: Int, val headers: Map<String,String>, val body: ByteArray)

  private fun responseError(code:Int,bytes:ByteArray):IllegalStateException {
    val raw=bytes.decodeToString()
    val parsed=runCatching { JSONObject(raw) }.getOrNull()
    val structured=parsed?.optJSONObject("error")
    val message=structured?.optString("message")?.takeIf { it.isNotBlank() && it!="null" }
      ?: parsed?.optString("detail")?.takeIf { it.isNotBlank() && it!="null" && !it.startsWith("[") }
      ?: raw.take(400).ifBlank { "The PC could not complete this request." }
    val requestId=structured?.optString("requestId")?.takeIf { it.isNotBlank() && it!="null" }
    val suppliedSteps=structured?.optJSONArray("recoverySteps")
    val steps=if(suppliedSteps!=null) (0 until suppliedSteps.length()).map{suppliedSteps.optString(it)}.filter{it.isNotBlank()} else emptyList()
    val guide=if(steps.isNotEmpty()) RecoveryGuide(
      structured?.optString("recoveryTitle")?.takeIf{it.isNotBlank() && it!="null"}?:"How to recover this action",
      steps,
      structured?.optString("recoveryAction")?.takeIf{it.isNotBlank() && it!="null"}?:"Follow these steps before retrying"
    ) else recoveryGuideFor(message)
    return StudioApiException("$message (HTTP $code${requestId?.let { ", request $it" }.orEmpty()})",guide)
  }

  private fun <T> withConnection(base: String, route: String, action: (HttpURLConnection) -> T): T {
    val clean = base.trim().trimEnd('/')
    return action(URL(clean + route).openConnection() as HttpURLConnection)
  }

  private fun readHttpLine(input: java.io.InputStream): String {
    val line=ByteArrayOutputStream()
    var previous=-1
    while(true) {
      val value=input.read()
      if(value<0)throw java.io.EOFException("Unexpected EOF in HTTPS response headers")
      if(previous==13 && value==10)break
      if(previous>=0)line.write(previous)
      previous=value
    }
    return line.toByteArray().toString(Charsets.ISO_8859_1)
  }

  private fun readExact(input: java.io.InputStream, count: Int): ByteArray {
    val bytes=ByteArray(count);var offset=0
    while(offset<count){val n=input.read(bytes,offset,count-offset);if(n<0)throw java.io.EOFException("Truncated HTTPS response body");offset+=n}
    return bytes
  }

  private fun readChunked(input: java.io.InputStream): ByteArray {
    val body=ByteArrayOutputStream()
    while(true){
      val size=readHttpLine(input).substringBefore(';').trim().toInt(16)
      if(size==0){while(readHttpLine(input).isNotEmpty()){};break}
      body.write(readExact(input,size));readExact(input,2)
    }
    return body.toByteArray()
  }

  private fun requestViaTailnetIp(base: String, route: String, token: String, method: String, body: ByteArray?,
                                  contentType: String, extra: Map<String,String>): RawHttpResponse {
    val parsed=Uri.parse(base.trim().trimEnd('/'))
    val host=parsed.host ?: throw IllegalStateException("Tailscale HTTPS address has no hostname")
    val port=parsed.port.takeIf{it>0} ?: 443
    val raw=Socket()
    raw.connect(InetSocketAddress(LEGACY_TAILNET_IPV4,port),15000)
    val tls=(SSLSocketFactory.getDefault() as SSLSocketFactory).createSocket(raw,host,port,true) as SSLSocket
    try {
      val sslParameters: SSLParameters=tls.sslParameters
      sslParameters.serverNames=listOf(javax.net.ssl.SNIHostName(host))
      tls.sslParameters=sslParameters
      tls.soTimeout=60000
      tls.startHandshake()
      if(!HttpsURLConnection.getDefaultHostnameVerifier().verify(host,tls.session))
        throw SSLPeerUnverifiedException("The tailnet certificate does not match $host")
      val output=java.io.BufferedOutputStream(tls.outputStream)
      val target=if(route.startsWith("/"))route else "/$route"
      fun sendHeader(name:String,value:String){output.write("$name: $value\r\n".toByteArray(Charsets.ISO_8859_1))}
      output.write("$method $target HTTP/1.1\r\n".toByteArray(Charsets.ISO_8859_1))
      sendHeader("Host",if(port==443)host else "$host:$port")
      sendHeader("X-Scail-Token",token);sendHeader("X-Scail-Client","android");sendHeader("Accept","application/json");sendHeader("Connection","close")
      extra.forEach{(name,value)->sendHeader(name,value)}
      if(body!=null)sendHeader("Content-Type",contentType)
      sendHeader("Content-Length",(body?.size ?: 0).toString())
      output.write("\r\n".toByteArray(Charsets.ISO_8859_1));body?.let{output.write(it)};output.flush()
      val input=java.io.BufferedInputStream(tls.inputStream)
      val statusLine=readHttpLine(input)
      val status=statusLine.split(' ').getOrNull(1)?.toIntOrNull() ?: throw IllegalStateException("Invalid HTTPS response: $statusLine")
      val headers=mutableMapOf<String,String>()
      while(true){val line=readHttpLine(input);if(line.isEmpty())break;val split=line.indexOf(':');if(split>0)headers[line.substring(0,split).trim().lowercase()]=line.substring(split+1).trim()}
      val response=when{
        headers["transfer-encoding"]?.contains("chunked",true)==true -> readChunked(input)
        headers["content-length"]?.toIntOrNull()!=null -> readExact(input,headers.getValue("content-length").toInt())
        else -> input.readBytes()
      }
      return RawHttpResponse(status,headers,response)
    } finally { tls.close() }
  }

  fun request(base: String, token: String, method: String, route: String, body: ByteArray? = null,
              contentType: String = "application/json", extra: Map<String, String> = emptyMap()): ByteArray {
    try {
      return withConnection(base,route){connection ->
        connection.connectTimeout=15000;connection.readTimeout=60000;connection.requestMethod=method
        connection.setRequestProperty("X-Scail-Token",token);connection.setRequestProperty("X-Scail-Client","android");connection.setRequestProperty("Accept","application/json")
        extra.forEach{(k,v)->connection.setRequestProperty(k,v)}
        if(body!=null){connection.doOutput=true;connection.setRequestProperty("Content-Type",contentType);connection.setChunkedStreamingMode(64*1024);connection.outputStream.use{it.write(body)}}
        val code=connection.responseCode;val stream=if(code in 200..299)connection.inputStream else connection.errorStream
        val bytes=stream?.use{it.readBytes()}?:ByteArray(0);connection.disconnect()
        if(code !in 200..299)throw responseError(code,bytes)
        bytes
      }
    } catch(e:UnknownHostException) {
      val parsed=Uri.parse(base.trim().trimEnd('/'))
      if(!parsed.scheme.equals("https",true) || !parsed.host.equals(LEGACY_TAILNET_HOST,true) || parsed.port<=0)throw e
      val response=requestViaTailnetIp(base,route,token,method,body,contentType,extra)
      if(response.status !in 200..299)throw responseError(response.status,response.body)
      return response.body
    }
  }
  fun json(base: String, token: String, method: String, route: String, payload: JSONObject? = null): JSONObject {
    val data = payload?.toString()?.toByteArray(Charsets.UTF_8)
    return JSONObject(request(base, token, method, route, data).decodeToString())
  }
  fun json(base: String, token: String, method: String, route: String, payload: JSONObject?, extra: Map<String, String>): JSONObject {
    val data = payload?.toString()?.toByteArray(Charsets.UTF_8)
    return JSONObject(request(base, token, method, route, data, extra = extra).decodeToString())
  }
  fun legacyUpload(base:String,token:String,projectId:String,role:String,uri:Uri,context:Context,filename:String,onBytes:(Long)->Unit):ByteArray {
    val route="/api/v1/projects/$projectId/media/$role?filename=${encodePath(filename)}"
    return withConnection(base,route) { c ->
      c.connectTimeout=15000;c.readTimeout=120000;c.requestMethod="PUT";c.doOutput=true
      c.setRequestProperty("X-Scail-Token",token);c.setRequestProperty("X-Scail-Client","android");c.setRequestProperty("Content-Type","application/octet-stream");c.setChunkedStreamingMode(64*1024)
      context.contentResolver.openInputStream(uri).use { input -> requireNotNull(input){"Cannot open selected media"};c.outputStream.use { out -> val buf=ByteArray(64*1024);var n:Int;var total=0L;while(input.read(buf).also{n=it}>0){out.write(buf,0,n);total+=n;onBytes(total)} } }
      val code=c.responseCode;val stream=if(code in 200..299)c.inputStream else c.errorStream;val result=stream?.use{it.readBytes()}?:ByteArray(0);c.disconnect()
      if(code !in 200..299)throw IllegalStateException("Upload failed HTTP $code: ${result.decodeToString().take(500)}")
      result
    }
  }
  fun upload(base:String,token:String,projectId:String,role:String,uri:Uri,context:Context,filename:String,resumable:Boolean,onBytes:(Long)->Unit):ByteArray {
    if(!resumable)return legacyUpload(base,token,projectId,role,uri,context,filename,onBytes)
    val resolver=context.contentResolver
    val digest=MessageDigest.getInstance("SHA-256");var size=0L
    resolver.openInputStream(uri).use { input -> requireNotNull(input){"Cannot open selected media"};val buf=ByteArray(1024*1024);var n:Int;while(input.read(buf).also{n=it}>0){digest.update(buf,0,n);size+=n} }
    require(size>0){"Selected media is empty"}
    val hash=digest.digest().joinToString(""){"%02x".format(it)}
    val init=json(base,token,"POST","/api/v1/projects/$projectId/uploads",JSONObject().put("role",role).put("filename",filename).put("size",size).put("sha256",hash))
    if(init.optBoolean("complete")) return JSONObject().put("project",init.getJSONObject("project")).toString().toByteArray()
    val uploadId=init.getString("uploadId");val chunkSize=init.getInt("chunkSize");val chunkCount=init.getInt("chunks")
    val received=mutableSetOf<Int>();val got=init.optJSONArray("received")?:JSONArray();for(i in 0 until got.length())received.add(got.getInt(i))
    resolver.openInputStream(uri).use { input ->
      requireNotNull(input){"Cannot reopen selected media"}
      val buf=ByteArray(chunkSize)
      for(index in 0 until chunkCount){
        val expected=minOf(chunkSize.toLong(),size-index.toLong()*chunkSize).toInt();var count=0
        while(count<expected){val n=input.read(buf,count,expected-count);if(n<0)throw IllegalStateException("Selected media ended before upload chunk $index");count+=n}
        val offset=index.toLong()*chunkSize
        if(index !in received){request(base,token,"PUT","/api/v1/projects/$projectId/uploads/$uploadId/chunks/$index",buf.copyOf(expected),"application/octet-stream");onBytes(offset+expected)}
        else onBytes(offset+expected)
      }
    }
    return request(base,token,"POST","/api/v1/projects/$projectId/uploads/$uploadId/complete").also { if(it.isEmpty())throw IllegalStateException("Upload completion returned an empty response") }
  }
  fun uploadFile(base:String,token:String,projectId:String,role:String,file:File,filename:String,resumable:Boolean,onBytes:(Long)->Unit):ByteArray {
    require(file.isFile && file.length()>0){"Staged media is missing or empty"}
    if(!resumable) {
      val route="/api/v1/projects/$projectId/media/$role?filename=${encodePath(filename)}"
      return withConnection(base,route) { c ->
        c.connectTimeout=15000;c.readTimeout=120000;c.requestMethod="PUT";c.doOutput=true
        c.setRequestProperty("X-Scail-Token",token);c.setRequestProperty("X-Scail-Client","android");c.setRequestProperty("Content-Type","application/octet-stream");c.setChunkedStreamingMode(64*1024)
        file.inputStream().use { input -> c.outputStream.use { out -> val buf=ByteArray(64*1024);var n:Int;var total=0L;while(input.read(buf).also{n=it}>0){out.write(buf,0,n);total+=n;onBytes(total)} } }
        val code=c.responseCode;val stream=if(code in 200..299)c.inputStream else c.errorStream;val bytes=stream?.use{it.readBytes()}?:ByteArray(0);c.disconnect()
        if(code !in 200..299)throw responseError(code,bytes)
        bytes
      }
    }
    val digest=MessageDigest.getInstance("SHA-256");var size=0L
    file.inputStream().use { input -> val buf=ByteArray(1024*1024);var n:Int;while(input.read(buf).also{n=it}>0){digest.update(buf,0,n);size+=n} }
    val hash=digest.digest().joinToString(""){"%02x".format(it)}
    val init=json(base,token,"POST","/api/v1/projects/$projectId/uploads",JSONObject().put("role",role).put("filename",filename).put("size",size).put("sha256",hash))
    if(init.optBoolean("complete")) return JSONObject().put("project",init.getJSONObject("project")).toString().toByteArray()
    val uploadId=init.getString("uploadId");val chunkSize=init.getInt("chunkSize");val chunkCount=init.getInt("chunks")
    val received=mutableSetOf<Int>();val got=init.optJSONArray("received")?:JSONArray();for(i in 0 until got.length())received.add(got.getInt(i))
    file.inputStream().use { input ->
      val buf=ByteArray(chunkSize)
      for(index in 0 until chunkCount){
        val expected=minOf(chunkSize.toLong(),size-index.toLong()*chunkSize).toInt();var count=0
        while(count<expected){val n=input.read(buf,count,expected-count);if(n<0)throw IllegalStateException("Staged media ended before upload chunk $index");count+=n}
        val offset=index.toLong()*chunkSize
        if(index !in received)request(base,token,"PUT","/api/v1/projects/$projectId/uploads/$uploadId/chunks/$index",buf.copyOf(expected),"application/octet-stream")
        onBytes(offset+expected)
      }
    }
    return request(base,token,"POST","/api/v1/projects/$projectId/uploads/$uploadId/complete").also { if(it.isEmpty())throw IllegalStateException("Upload completion returned an empty response") }
  }
  fun download(base:String,token:String,route:String,target:File,expectedSha256:String="",onBytes:(Long,Long)->Unit):File {
    fun fileDigest(file:File):String {
      val digest=MessageDigest.getInstance("SHA-256")
      file.inputStream().use { input -> val buffer=ByteArray(1024*1024);while(true){val count=input.read(buffer);if(count<0)break;digest.update(buffer,0,count)} }
      return digest.digest().joinToString(""){"%02x".format(it)}
    }
    if(expectedSha256.isNotBlank() && target.isFile && fileDigest(target).equals(expectedSha256,true)) {
      onBytes(target.length(),target.length());return target
    }
    fun verified(file:File):File {
      if(expectedSha256.isNotBlank() && !fileDigest(file).equals(expectedSha256,true)) {
        file.delete()
        throw IllegalStateException("The downloaded video did not match this result. Please download it again.")
      }
      return file
    }
    try {
      return withConnection(base,route) { c ->
        c.connectTimeout=15000;c.readTimeout=120000;c.setRequestProperty("X-Scail-Token",token);c.setRequestProperty("X-Scail-Client","android")
        val offset=if(target.isFile)target.length() else 0L
        if(offset>0)c.setRequestProperty("Range","bytes=$offset-")
        val code=c.responseCode
        if(code !in listOf(200,206)){c.disconnect();if(code==416 && target.exists()){target.delete();return@withConnection download(base,token,route,target,expectedSha256,onBytes)};throw IllegalStateException("Download failed HTTP $code")}
        val append=code==206 && offset>0
        val rangeTotal=c.getHeaderField("Content-Range")?.substringAfterLast('/')?.toLongOrNull()
        val length=rangeTotal ?: if(append)c.contentLengthLong+offset else c.contentLengthLong
        var total=if(append)offset else 0L
        c.inputStream.use{input->FileOutputStream(target,append).use{out->val buf=ByteArray(1024*1024);var n:Int;while(input.read(buf).also{n=it}>0){out.write(buf,0,n);total+=n;onBytes(total,length)}}}
        c.disconnect();verified(target)
      }
    } catch(e:UnknownHostException) {
      val parsed=Uri.parse(base.trim().trimEnd('/'))
      if(!parsed.scheme.equals("https",true)||!parsed.host.equals(LEGACY_TAILNET_HOST,true)||parsed.port<=0)throw e
      var offset=if(target.isFile)target.length() else 0L
      val chunkSize=8*1024*1024
      while(true) {
        val end=offset+chunkSize-1
        val response=requestViaTailnetIp(base,route,token,"GET",null,"application/json",mapOf("Range" to "bytes=$offset-$end"))
        if(response.status==416 && offset>0)break
        if(response.status !in listOf(200,206))throw IllegalStateException("Download failed HTTP ${response.status}: ${response.body.decodeToString().take(500)}")
        if(response.status==200) {
          FileOutputStream(target,false).use{it.write(response.body)}
          onBytes(response.body.size.toLong(),response.body.size.toLong());return verified(target)
        }
        if(response.body.isEmpty())break
        val total=response.headers["content-range"]?.substringAfterLast('/')?.toLongOrNull() ?: -1L
        FileOutputStream(target,offset>0).use{it.write(response.body)}
        offset+=response.body.size;onBytes(offset,total)
        if(total>0 && offset>=total)break
        if(response.body.size<chunkSize)break
      }
      return verified(target)
    }
  }
  fun encodePath(value: String) = URLEncoder.encode(value, "UTF-8")
}

internal object TokenVault {
  private const val alias="scail-studio-pairing-token"
  private fun key(): SecretKey {
    val store=KeyStore.getInstance("AndroidKeyStore").apply{load(null)}
    (store.getKey(alias,null) as? SecretKey)?.let{return it}
    val generator=KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES,"AndroidKeyStore")
    generator.init(KeyGenParameterSpec.Builder(alias,KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
      .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).setRandomizedEncryptionRequired(true).build())
    return generator.generateKey()
  }
  fun encrypt(value:String):String {
    if(value.isBlank()) return ""
    val cipher=Cipher.getInstance("AES/GCM/NoPadding");cipher.init(Cipher.ENCRYPT_MODE,key())
    val body=cipher.doFinal(value.toByteArray(Charsets.UTF_8))
    return Base64.encodeToString(cipher.iv+body,Base64.NO_WRAP)
  }
  fun decrypt(value:String):String {
    if(value.isBlank()) return ""
    return runCatching { val bytes=Base64.decode(value,Base64.NO_WRAP);require(bytes.size>12);val cipher=Cipher.getInstance("AES/GCM/NoPadding");cipher.init(Cipher.DECRYPT_MODE,key(),GCMParameterSpec(128,bytes.copyOfRange(0,12)));String(cipher.doFinal(bytes.copyOfRange(12,bytes.size)),Charsets.UTF_8) }.getOrDefault("")
  }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun SCAILStudioApp() {
  val context = LocalContext.current
  val scope = rememberCoroutineScope()
  val mediaUploadMutex=remember { Mutex() }
  val activeMediaUploadJobs=remember { mutableStateMapOf<String,Job>() }
  val workflow:StudioWorkflowViewModel = viewModel()
  val lifecycleOwner = LocalLifecycleOwner.current
  val prefs = remember { context.getSharedPreferences("scail-studio", Context.MODE_PRIVATE) }
  var notificationsDenied by remember {
    mutableStateOf(android.os.Build.VERSION.SDK_INT >= 33 &&
      prefs.getBoolean("notificationPermissionDenied", false) &&
      context.checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) != android.content.pm.PackageManager.PERMISSION_GRANTED)
  }
  val notificationPermissionLauncher=rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
    prefs.edit().putBoolean("notificationPermissionPrompted",true).putBoolean("notificationPermissionDenied",!granted).apply()
    notificationsDenied = !granted
  }
  var endpoint by remember { mutableStateOf(prefs.getString("endpoint", "") ?: "") }
  var token by remember { mutableStateOf(TokenVault.decrypt(prefs.getString("tokenCipher", "") ?: "")) }
  var tab by remember { mutableIntStateOf(0) }
  var clipCatalogItems by remember { mutableStateOf(listOf<JSONObject>()) }
  var catalogSearch by rememberSaveable { mutableStateOf("") }
  var catalogFavoritesOnly by rememberSaveable { mutableStateOf(false) }
  var clipCatalogSupported by remember { mutableStateOf(false) }
  var catalogLoaded by remember { mutableStateOf(false) }
  var catalogError by remember { mutableStateOf("") }
  var wizardStep by remember { mutableIntStateOf(prefs.getInt("wizardStep",1).coerceIn(1,6)) }
  var wizardRestored by remember { mutableStateOf(false) }
  var maskAttachmentSha by remember { mutableStateOf("") }
  var maskAttachmentVideoRevision by remember { mutableStateOf("") }
  var maskAttachmentMaskSha by remember { mutableStateOf("") }
  var maskAttachmentStartFrame by remember { mutableIntStateOf(-1) }
  var maskAttachmentEndFrame by remember { mutableIntStateOf(-1) }
  var zoomBitmap by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
  var zoomTitle by remember { mutableStateOf("") }
  var zoomFrames by remember { mutableStateOf(emptyList<Pair<Double,android.graphics.Bitmap>>()) }
  var zoomFrameIndex by remember { mutableIntStateOf(0) }
  var zoomFrameVariant by remember { mutableStateOf("raw") }
  var qwenReviewTab by remember { mutableIntStateOf(0) }
  var guideSha256 by remember { mutableStateOf("") }
  var guideJobId by remember { mutableStateOf("") }
  var preparedReferenceId by remember { mutableStateOf("") }
  var preparedReferenceRoute by remember { mutableStateOf("") }
  var preparedReferenceStatus by remember { mutableStateOf("") }
  var preparedReferenceError by remember { mutableStateOf("") }
  var preparedReferenceImageSha by remember { mutableStateOf("") }
  var preparedReferenceMaskSha by remember { mutableStateOf("") }
  var preparedReferenceSourceRevision by remember { mutableStateOf("") }
  var preparedReferenceBitmap by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
  var preparedReferenceMaskBitmap by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
  var preparedReferenceSourceBitmap by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
  var preparedReferenceEditableMaskBitmap by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
  var preparedReferenceEditorMode by remember { mutableStateOf(true) }
  var preparedReferenceCorrectionsDirty by remember { mutableStateOf(false) }
  var showPreparedMask by remember { mutableStateOf(false) }
  var preparedReferenceIncludeMode by remember { mutableStateOf(true) }
  val preparedReferencePoints = remember { mutableStateListOf<TapPoint>() }
  var originalReferenceSha256 by remember { mutableStateOf("") }
  var qwenAppearance by remember { mutableStateOf("") }
  var qwenRotationSupported by remember { mutableStateOf(false) }
  var qwenAppearanceKeyLoaded by remember { mutableStateOf("") }
  var qwenSeed by remember { mutableIntStateOf(prefs.getInt("qwenNextSeed", 42017)) }
  var lastQwenSeed by remember { mutableIntStateOf(-1) }
  val resultPreviewBitmaps=remember { mutableStateMapOf<String,List<Pair<Double,android.graphics.Bitmap>>>() }
  val createListState=rememberLazyListState()
  var showConnection by remember { mutableStateOf(false) }
  var companionRestarting by remember { mutableStateOf(false) }
  var companionRestartMessage by remember { mutableStateOf("") }
  var projectId by remember { mutableStateOf(prefs.getString("projectId", "") ?: "") }
  var qwenFrameRotation by remember(projectId) { mutableIntStateOf(prefs.getInt("qwenRotation:$projectId",0)) }
  var projectName by remember { mutableStateOf(prefs.getString("projectName","SCAIL project") ?: "SCAIL project") }
  var referenceUri by remember { mutableStateOf<Uri?>(null) }
  var videoUri by remember { mutableStateOf<Uri?>(null) }
  var pendingReferenceBitmap by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
  var pendingVideoBitmap by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
  var referenceSavedOnPc by remember { mutableStateOf(false) }
  var videoSavedOnPc by remember { mutableStateOf(false) }
  var referenceReplaceConfirmation by remember { mutableStateOf(prefs.getBoolean("referenceReplaceConfirmation",false)) }
  var videoReplaceConfirmation by remember { mutableStateOf(prefs.getBoolean("videoReplaceConfirmation",false)) }
  var referenceSelectionName by remember { mutableStateOf(prefs.getString("selectionName:reference","").orEmpty()) }
  var videoSelectionName by remember { mutableStateOf(prefs.getString("selectionName:video","").orEmpty()) }
  var referenceSelectionBytes by remember { mutableLongStateOf(prefs.getLong("selectionBytes:reference",0L)) }
  var videoSelectionBytes by remember { mutableLongStateOf(prefs.getLong("selectionBytes:video",0L)) }
  var referenceSavedName by remember { mutableStateOf(prefs.getString("savedName:reference","").orEmpty()) }
  var videoSavedName by remember { mutableStateOf(prefs.getString("savedName:video","").orEmpty()) }
  var referenceSavedBytes by remember { mutableLongStateOf(prefs.getLong("savedBytes:reference",0L)) }
  var videoSavedBytes by remember { mutableLongStateOf(prefs.getLong("savedBytes:video",0L)) }
  var videoSavedWidth by remember { mutableIntStateOf(0) }
  var videoSavedHeight by remember { mutableIntStateOf(0) }
  var videoSelectionWidth by remember { mutableIntStateOf(0) }
  var videoSelectionHeight by remember { mutableIntStateOf(0) }
  var videoSelectionDurationMs by remember { mutableLongStateOf(0L) }
  var referenceUploadState by remember { mutableStateOf(prefs.getString("mediaUploadState:reference","empty").orEmpty()) }
  var videoUploadState by remember { mutableStateOf(prefs.getString("mediaUploadState:video","empty").orEmpty()) }
  var referenceTransferOperationId by remember { mutableStateOf("") }
  var videoTransferOperationId by remember { mutableStateOf("") }
  var referenceTransferredBytes by remember { mutableLongStateOf(0L) }
  var videoTransferredBytes by remember { mutableLongStateOf(0L) }
  var referenceTransferTotalBytes by remember { mutableLongStateOf(0L) }
  var videoTransferTotalBytes by remember { mutableLongStateOf(0L) }
  var referencePreviewUnavailable by remember { mutableStateOf(false) }
  var videoPreviewUnavailable by remember { mutableStateOf(false) }
  var pendingReferenceUpload by remember { mutableStateOf(prefs.getBoolean("pendingReferenceUpload",false)) }
  var pendingVideoUpload by remember { mutableStateOf(prefs.getBoolean("pendingVideoUpload",false)) }
  var referenceStaging by remember { mutableStateOf(false) }
  var videoStaging by remember { mutableStateOf(false) }
  var referenceStagedPath by remember { mutableStateOf(prefs.getString("selectedMediaPath:reference","").orEmpty()) }
  var videoStagedPath by remember { mutableStateOf(prefs.getString("selectedMediaPath:video","").orEmpty()) }
  var mediaReady by remember { mutableStateOf(false) }
  var busy by remember { mutableStateOf(false) }
  var status by remember { mutableStateOf("Connect to your PC companion to begin") }
  var actionError by workflow.actionError
  var actionRecovery by remember { mutableStateOf<RecoveryGuide?>(null) }
  var recoveryDialog by remember { mutableStateOf<RecoveryGuide?>(null) }
  var serverState by remember { mutableStateOf(when(prefs.getString("backgroundConnectionState","")) { "connected"->"PC connected";"reconnecting"->"Reconnecting to PC";else->if(prefs.getString("endpoint","").isNullOrBlank())"Not connected" else "Checking PC connection…" }) }
  var connectionRefresh by remember { mutableIntStateOf(0) }
  var appInForeground by remember(lifecycleOwner) { mutableStateOf(lifecycleOwner.lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) }
  var currentFrame by remember { mutableIntStateOf(prefs.getInt("currentFrame",0)) }
  var totalFrames by remember { mutableIntStateOf(1) }
  var mediaFps by remember { mutableFloatStateOf(23.976f) }
  var trimStartFrame by remember { mutableIntStateOf(0) }
  var trimEndFrame by remember { mutableIntStateOf(0) }
  var trimSupported by remember { mutableStateOf(false) }
  var resumableUploadsSupported by remember { mutableStateOf(false) }
  var encryptedPhoneUploads by remember { mutableStateOf(false) }
  var frameBitmap by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
  var referenceBitmap by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
  var referenceBitmapSha by remember { mutableStateOf("") }
  var maskBitmap by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
  var maskOverlayError by remember { mutableStateOf("") }
  var maskOverlayReload by remember { mutableIntStateOf(0) }
  var guideBitmap by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
  var serverMaskReady by remember { mutableStateOf(false) }
  var serverMaskStartFrame by remember { mutableIntStateOf(-1) }
  var serverMaskEndFrame by remember { mutableIntStateOf(-1) }
  var serverMaskCorrectionFrames by remember { mutableStateOf(emptyList<Int>()) }
  var trackedSelection by remember { mutableStateOf("") }
  // The periodic companion refresh must not replace points currently being
  // edited on the phone with the last points saved on the PC.
  var localMaskPointsDirty by remember { mutableStateOf(false) }
  var maskPointsSaveState by remember { mutableStateOf("Saved") }
  var showAdvanced by remember { mutableStateOf(false) }
  var showClipTools by remember { mutableStateOf(false) }
  var showQwen by remember { mutableStateOf(false) }
  var showMediaTools by remember { mutableStateOf(false) }
  var clipChoice by remember { mutableStateOf("") }
  var partialTrimConfirmed by remember { mutableStateOf(false) }
  var faceDecision by remember { mutableStateOf("") }
  var faceTargetMode by remember { mutableStateOf("all_female") }
  var finishingChoice by remember { mutableStateOf("") }
  var approvedMaskSha by remember { mutableStateOf("") }
  var serverMaskSha by remember { mutableStateOf("") }
  var currentMediaRevision by remember { mutableStateOf("") }
  var currentVideoRevision by remember { mutableStateOf("") }
  var frameBitmapVideoRevision by remember { mutableStateOf("") }
  var approvedReferenceSha by remember { mutableStateOf("") }
  var checklistKeyLoaded by remember { mutableStateOf("") }
  var referenceRouteDirty by remember { mutableStateOf(false) }
  val autoUpscale=finishingChoice=="upscale"
  val taps = remember { mutableStateListOf<TapPoint>() }
  val maskPointWriteMutex = remember { Mutex() }
  val selectionSignature = taps.joinToString("|") { "${it.frame}:${it.x}:${it.y}:${it.include}" }
  val maskCoversSelection=(serverMaskStartFrame==0 && serverMaskEndFrame>=totalFrames-1) ||
    (serverMaskStartFrame==trimStartFrame && serverMaskEndFrame==trimEndFrame)
  val maskReady = serverMaskReady && maskCoversSelection && selectionSignature == trackedSelection && taps.any { it.include }
  var includeMode by remember { mutableStateOf(true) }
  var referenceChoice by remember { mutableStateOf("") }
  val maskConfirmed=maskReady && approvedMaskSha.isNotBlank() && approvedMaskSha==serverMaskSha
  fun invalidateMaskAttachment() {
    maskAttachmentSha = ""
    maskAttachmentVideoRevision = ""
    maskAttachmentMaskSha = ""
    maskAttachmentStartFrame = -1
    maskAttachmentEndFrame = -1
  }
  var preset by remember { mutableStateOf("Fast 480p · 8 steps · experimental (no adapter/cache)") }
  var resolution by remember { mutableStateOf("832×480") }
  var stepCount by remember { mutableStateOf("8") }
  var seedValue by remember { mutableStateOf("42017") }
  var cfgValue by remember { mutableStateOf("1") }
  var shiftValue by remember { mutableStateOf("1") }
  var loraStrength by remember { mutableStateOf("1.0") }
  var renderPrompt by remember { mutableStateOf("A person matching the visible appearance, hairstyle, and clothing in the approved reference is present at the selected subject's location in the original scene, performing the source video's actions and interacting with the same nearby objects. The original camera, lighting, background, and scene remain consistent. Natural anatomy and movement, realistic skin texture, realistic, photoreal.") }
  var referenceFit by remember { mutableStateOf("Preserve full photo") }
  var cache by remember { mutableStateOf("Off") }
  var lora by remember { mutableStateOf("None") }
  var loraOptions by remember { mutableStateOf(listOf("None","LightX2V rank-128")) }
  var faceChoice by remember { mutableStateOf(prefs.getString("faceChoice", "Off") ?: "Off") }
  var faceModels by remember { mutableStateOf(listOf<String>()) }
  var faceForgeReady by remember { mutableStateOf(false) }
  var faceForgeState by remember { mutableStateOf("offline") }
  var trimPreviewEdge by remember { mutableIntStateOf(0) }
  var durableFacePipeline by remember { mutableStateOf(false) }
  var renderStandbySupported by remember { mutableStateOf(false) }
  val chosenFaceDecision=if(faceDecision=="auto" && (faceChoice.isBlank() || faceChoice=="Off")) "" else faceDecision
  val currentFrameReady=frameBitmap!=null && !pendingVideoUpload && maskFrameMatchesVideo(frameBitmapVideoRevision,currentVideoRevision)
  val checklist=CreationChecklistState(mediaReady && currentFrameReady && referenceBitmap!=null,maskReady,maskConfirmed,clipChoice,if(approvedReferenceSha.isNotBlank()) referenceChoice else "",chosenFaceDecision,finishingChoice)
  val completedSteps=checklist.checks.mapIndexed{i,pair->if(i==1)pair.second && maskAttachmentSha.isNotBlank() else pair.second}.count{it}
  val canAdvance=canAdvanceCreationStep(wizardStep,checklist.mediaLoaded,clipChoice,maskConfirmed,maskAttachmentSha.isNotBlank(),referenceChoice,approvedReferenceSha.isNotBlank(),chosenFaceDecision,finishingChoice)
  val canContinueMedia=canContinueMediaSetup(referenceSavedOnPc,videoSavedOnPc,pendingReferenceUpload,pendingVideoUpload,
    referenceStaging,videoStaging,referenceReplaceConfirmation,videoReplaceConfirmation)
  val nextReason=when(wizardStep) {
    1->"Choose and upload the missing photo or video."
    2->"Choose Full clip or Trim."
    3->"Build, review and send the person mask."
    4->"Prepare and approve the appearance reference."
    5->if(faceDecision=="auto" && (faceChoice.isBlank() || faceChoice=="Off")) "Choose a FaceForge identity." else "Choose FaceForge and upscaling options, including None."
    else->""
  }
  val faceCandidatesByArtifact=remember { mutableStateMapOf<String,List<FaceCandidate>>() }
  val faceScansByArtifact=remember { mutableStateMapOf<String,JSONObject>() }
  val selectedFaceTrackByArtifact=remember { mutableStateMapOf<String,Int>() }
  val submittedFaceCandidateByArtifact=remember { mutableStateMapOf<String,String>() }
  val resultFaceChoiceByArtifact=remember { mutableStateMapOf<String,String>() }
  val resultBusy=workflow.resultBusy
  val resultMessages=workflow.resultMessages
  val resultRecoveryByArtifact=remember { mutableStateMapOf<String,RecoveryGuide>() }
  var results by remember { mutableStateOf(listOf<JSONObject>()) }
  var jobs by remember { mutableStateOf(listOf<JSONObject>()) }
  var standbyRenders by remember { mutableStateOf(listOf<JSONObject>()) }
  val pendingCancellationIds = remember { mutableStateListOf<String>() }
  var activeJob by remember { mutableStateOf(prefs.getString("activeJobId", "") ?: "") }
  var activeJobInfo by remember { mutableStateOf<JSONObject?>(null) }
  var showJobProgressDetails by remember { mutableStateOf(false) }
  var activeJobStartedAtMs by remember { mutableLongStateOf(0L) }
  var activeJobLastUpdateAtMs by remember { mutableLongStateOf(0L) }
  var activeJobLastProgressAtMs by remember { mutableLongStateOf(0L) }
  var activeJobRemainingSeconds by remember { mutableStateOf<Long?>(null) }
  var busyStartedAtMs by remember { mutableLongStateOf(0L) }
  var progressClockMs by remember { mutableLongStateOf(System.currentTimeMillis()) }
  var progress by remember { mutableFloatStateOf(0f) }
  var downloadStatus by remember { mutableStateOf("") }

  DisposableEffect(lifecycleOwner) {
    val observer = LifecycleEventObserver { _, event ->
      when (event) {
        Lifecycle.Event.ON_START -> {
          appInForeground = true; BackgroundOperationStore.setForeground(context,true); connectionRefresh++
          serverState=when(prefs.getString("backgroundConnectionState","")) { "connected"->"PC connected";"reconnecting"->"Reconnecting to PC";"paused_timeout"->"Reconnecting to PC";"checking"->"Checking PC connection…";else->if(endpoint.isBlank())"Not connected" else "Checking PC connection…" }
          if(shouldResumeConnectionWatch(endpoint,token,prefs.getBoolean("backgroundConnectionEnabled",false),prefs.getBoolean("backgroundConnectionManuallyStopped",false),prefs.getString("backgroundConnectionState","").orEmpty(),prefs.getLong("backgroundConnectionCheckedAt",0L),System.currentTimeMillis())) BackgroundSyncService.startConnectionWatch(context)
          notificationsDenied = android.os.Build.VERSION.SDK_INT >= 33 &&
            context.checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) != android.content.pm.PackageManager.PERMISSION_GRANTED
          if((context as? android.app.Activity)?.intent?.getBooleanExtra("openJobs",false)==true) {
            tab=1;(context as? android.app.Activity)?.intent?.removeExtra("openJobs")
          }
        }
        Lifecycle.Event.ON_STOP -> { appInForeground = false; BackgroundOperationStore.setForeground(context,false) }
        else -> Unit
      }
    }
    lifecycleOwner.lifecycle.addObserver(observer)
    onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
  }

  LaunchedEffect(activeJob,busy,tab,wizardStep) {
    while(activeJob.isNotBlank() || (busy && tab==0 && wizardStep==3)) {
      progressClockMs=System.currentTimeMillis()
      delay(1000)
    }
  }
  LaunchedEffect(projectId,currentFrame) {
    delay(250)
    prefs.edit().putInt("currentFrame",currentFrame).apply()
  }

  fun resetSetupDecisions() {
    clipChoice="";partialTrimConfirmed=false;faceDecision="";finishingChoice="";faceChoice="Off";approvedMaskSha="";serverMaskSha="";maskAttachmentSha="";wizardStep=1
    currentMediaRevision="";approvedReferenceSha="";originalReferenceSha256="";guideSha256="";guideJobId="";checklistKeyLoaded="";referenceChoice="";showQwen=false;referenceRouteDirty=false;serverMaskReady=false
  }
  fun setMediaUploadState(role:String,value:String) {
    if(role=="reference") referenceUploadState=value else videoUploadState=value
    prefs.edit().putString("mediaUploadState:$role",value).apply()
  }
  fun selectedMediaRevision(role:String):String = prefs.getString("pendingUploadKey:$role","").orEmpty()
  fun clearPendingMediaSelection(role:String,expectedRevision:String):Boolean {
    if(expectedRevision.isNotBlank() && selectedMediaRevision(role)!=expectedRevision) return false
    prefs.edit().remove("pendingUploadKey:$role").remove("${role}Uri").remove("selectedMediaPath:$role")
      .remove("selectionName:$role").remove("selectionBytes:$role")
      .putBoolean(if(role=="reference")"pendingReferenceUpload" else "pendingVideoUpload",false)
      .putBoolean(if(role=="reference")"referenceReplaceConfirmation" else "videoReplaceConfirmation",false).apply()
    if(role=="reference") {
      referenceUri=null;referenceStagedPath="";referenceStaging=false;pendingReferenceBitmap=null
      pendingReferenceUpload=false;referenceReplaceConfirmation=false;referenceSelectionName="";referenceSelectionBytes=0L
      referenceTransferOperationId="";referenceTransferredBytes=0L;referenceTransferTotalBytes=0L
      setMediaUploadState(role,if(referenceSavedOnPc)"saved" else "empty")
    } else {
      videoUri=null;videoStagedPath="";videoStaging=false;pendingVideoBitmap=null
      pendingVideoUpload=false;videoReplaceConfirmation=false;videoSelectionName="";videoSelectionBytes=0L
      videoTransferOperationId="";videoTransferredBytes=0L;videoTransferTotalBytes=0L
      setMediaUploadState(role,if(videoSavedOnPc)"saved" else "empty")
    }
    prefs.edit().putBoolean("mediaSelectionPending",pendingReferenceUpload||pendingVideoUpload).apply()
    return true
  }
  fun cancelMediaUpload(role:String) {
    val revision=selectedMediaRevision(role)
    val operation=BackgroundOperationStore.all(context).firstOrNull {
      it.optString("transferKind")=="upload" && it.optString("role")==role && it.optString("intentKey")==revision &&
        it.optString("state") in listOf("queued","running","reconnecting")
    }
    activeMediaUploadJobs[revision]?.cancel()
    if(operation!=null) BackgroundSyncService.cancelTransfer(context,operation.optString("id"))
    setMediaUploadState(role,"canceled")
  }
  fun invalidateReferenceApproval() {
    approvedReferenceSha="";referenceChoice="";referenceRouteDirty=true;showQwen=true
    guideBitmap=null;guideSha256="";guideJobId="";preparedReferenceId="";preparedReferenceRoute=""
    preparedReferenceStatus="";preparedReferenceImageSha="";preparedReferenceMaskSha="";preparedReferenceSourceRevision=""
    preparedReferenceBitmap=null;preparedReferenceMaskBitmap=null;preparedReferenceSourceBitmap=null;preparedReferenceEditableMaskBitmap=null;preparedReferencePoints.clear();preparedReferenceCorrectionsDirty=false
  }
  fun stagePickerSelection(role:String,uri:Uri,selectionId:String=UUID.randomUUID().toString()) {
    val key="pendingUploadKey:$role"
    val id=selectionId
    prefs.edit().putString(key,id).putString("${role}Uri",uri.toString()).remove("selectedMediaPath:$role").commit()
    if(role=="reference"){referenceStagedPath="";referenceStaging=true;pendingReferenceBitmap=null}
    else {videoStagedPath="";videoStaging=true;pendingVideoBitmap=null}
    setMediaUploadState(role,"staging")
    scope.launch {
      try {
        val metadata=withContext(Dispatchers.IO){inspectSelectedMedia(context,uri,role)}
        val staged=BackgroundTransferRunner.persistPickerSelection(context,uri,role,id)
        if(prefs.getString(key,"")==id) {
          prefs.edit().putString("selectedMediaPath:$role",staged.absolutePath).putString("selectionName:$role",metadata.displayName)
            .putLong("selectionBytes:$role",metadata.sizeBytes).apply()
          if(role=="reference") {
            referenceStagedPath=staged.absolutePath;referenceStaging=false
            referenceSelectionName=metadata.displayName;referenceSelectionBytes=metadata.sizeBytes
            setMediaUploadState(role,if(referenceReplaceConfirmation)"confirmation" else "ready")
          } else {
            videoStagedPath=staged.absolutePath;videoStaging=false
            videoSelectionName=metadata.displayName;videoSelectionBytes=metadata.sizeBytes
            videoSelectionWidth=metadata.width;videoSelectionHeight=metadata.height;videoSelectionDurationMs=metadata.durationMs
            pendingVideoBitmap=metadata.videoPreview
            setMediaUploadState(role,if(videoReplaceConfirmation)"confirmation" else "ready")
          }
        }
      } catch(e:Exception) {
        if(prefs.getString(key,"")==id) {
          if(role=="reference") referenceStaging=false else videoStaging=false
          setMediaUploadState(role,"failed")
          status=e.message ?: "Could not save the selected file. Choose it again."
          actionError=status
        }
      }
    }
  }
  val imagePicker = rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) { uri ->
    if(uri==null) { status="Photo selection cancelled; the current photo is unchanged.";return@rememberLauncherForActivityResult }
    referenceUri = uri
    val revision=UUID.randomUUID().toString()
    referenceReplaceConfirmation=referenceSavedOnPc
    pendingReferenceUpload=true
    pendingReferenceBitmap=null
    prefs.edit().putString("pendingUploadKey:reference",revision).putString("referenceUri",uri.toString())
      .putBoolean("referenceReplaceConfirmation",referenceReplaceConfirmation)
      .putBoolean("mediaSelectionPending",true).putBoolean("pendingReferenceUpload",true).commit()
    setMediaUploadState("reference",if(referenceSavedOnPc)"confirmation" else "staging")
    status=if(referenceSavedOnPc)"Review the new photo and confirm replacement." else "Photo selected. Saving it to the PC."
    runCatching { context.contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION) }
    stagePickerSelection("reference",uri,revision)
  }
  val videoPicker = rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) { uri ->
    if (uri == null) { status="Video selection cancelled; the current video is unchanged.";return@rememberLauncherForActivityResult }
    videoUri = uri
    val revision=UUID.randomUUID().toString()
    videoReplaceConfirmation=videoSavedOnPc
    pendingVideoUpload=true
    pendingVideoBitmap=null
    prefs.edit().putString("pendingUploadKey:video",revision).putString("videoUri",uri.toString())
      .putBoolean("videoReplaceConfirmation",videoReplaceConfirmation)
      .putBoolean("mediaSelectionPending",true).putBoolean("pendingVideoUpload",true).commit()
    setMediaUploadState("video",if(videoSavedOnPc)"confirmation" else "staging")
    status=if(videoSavedOnPc)"Review the new video and confirm replacement." else "Video selected. Saving it to the PC."
    runCatching { context.contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION) }
    stagePickerSelection("video",uri,revision)
  }
  LaunchedEffect(Unit) {
    referenceUri = prefs.getString("referenceUri",null)?.let(Uri::parse)
    videoUri = prefs.getString("videoUri",null)?.let(Uri::parse)
    referenceStagedPath=prefs.getString("selectedMediaPath:reference","").orEmpty()
    videoStagedPath=prefs.getString("selectedMediaPath:video","").orEmpty()
    // Migrate old drafts, then discard stale pending flags without a selected
    // URI so replacing one role can never make the other role mandatory.
    if(prefs.getBoolean("mediaSelectionPending",false) && !pendingReferenceUpload && !pendingVideoUpload) {
      pendingReferenceUpload=referenceUri!=null;pendingVideoUpload=videoUri!=null
    }
    pendingReferenceUpload=pendingMediaSelectionIsValid(pendingReferenceUpload,referenceUri?.toString().orEmpty())
    pendingVideoUpload=pendingMediaSelectionIsValid(pendingVideoUpload,videoUri?.toString().orEmpty())
    val selectionPrefs=prefs.edit().putBoolean("pendingReferenceUpload",pendingReferenceUpload)
      .putBoolean("pendingVideoUpload",pendingVideoUpload).putBoolean("mediaSelectionPending",pendingReferenceUpload||pendingVideoUpload)
    if(pendingReferenceUpload && prefs.getString("pendingUploadKey:reference","").isNullOrBlank()) selectionPrefs.putString("pendingUploadKey:reference",UUID.randomUUID().toString())
    if(pendingVideoUpload && prefs.getString("pendingUploadKey:video","").isNullOrBlank()) selectionPrefs.putString("pendingUploadKey:video",UUID.randomUUID().toString())
    selectionPrefs.commit()
    if(pendingReferenceUpload && referenceStagedPath.let { it.isBlank() || !File(it).isFile }) {
      val uri=referenceUri;val id=prefs.getString("pendingUploadKey:reference","").orEmpty()
      if(uri!=null && id.isNotBlank()) stagePickerSelection("reference",uri,id)
    }
    if(pendingVideoUpload && videoStagedPath.let { it.isBlank() || !File(it).isFile }) {
      val uri=videoUri;val id=prefs.getString("pendingUploadKey:video","").orEmpty()
      if(uri!=null && id.isNotBlank()) stagePickerSelection("video",uri,id)
    }
  }
  LaunchedEffect(referenceUri) {
    val uri=referenceUri
    if(uri!=null) {
      val revision=selectedMediaRevision("reference")
      val bitmap=withContext(Dispatchers.IO){runCatching { decodePickerPreview(context,uri) }.getOrNull()}
      if(referenceUri==uri && selectedMediaRevision("reference")==revision) pendingReferenceBitmap=bitmap
    }
  }
  val repository=remember(endpoint,token) { StudioRepository(endpoint,token) }
  suspend fun api(method: String, route: String, payload: JSONObject? = null, extra: Map<String, String> = emptyMap()) =
    repository.json(method,route,payload,extra)
  fun loadChecklist(p:JSONObject) {
    referenceSavedOnPc=p.optString("reference_path").let{it.isNotBlank() && it!="null"}
    videoSavedOnPc=p.optString("video_path").let{it.isNotBlank() && it!="null"}
    if(!pendingReferenceUpload) setMediaUploadState("reference",if(referenceSavedOnPc)"saved" else "empty")
    if(!pendingVideoUpload) setMediaUploadState("video",if(videoSavedOnPc)"saved" else "empty")
    val savedReferenceName=p.optString("reference_filename","").takeUnless{it=="null"}.orEmpty()
    val savedVideoName=p.optString("video_filename","").takeUnless{it=="null"}.orEmpty()
    if(savedReferenceName.isNotBlank()) { referenceSavedName=savedReferenceName;referenceSavedBytes=p.optLong("reference_bytes",referenceSavedBytes);prefs.edit().putString("savedName:reference",referenceSavedName).putLong("savedBytes:reference",referenceSavedBytes).apply() }
    if(savedVideoName.isNotBlank()) { videoSavedName=savedVideoName;videoSavedBytes=p.optLong("video_bytes",videoSavedBytes);prefs.edit().putString("savedName:video",savedVideoName).putLong("savedBytes:video",videoSavedBytes).apply() }
    videoSavedWidth=p.optInt("width",0);videoSavedHeight=p.optInt("height",0)
    val nextMediaRevision=p.optString("media_revision","")
    val nextVideoRevision=p.optString("video_revision","")
    val projectKey=p.optString("id",projectId)
    val previousVideoRevision=currentVideoRevision.ifBlank { prefs.getString("loadedVideoRevision:$projectKey","").orEmpty() }
    val videoChanged=videoDraftChanged(previousVideoRevision,nextVideoRevision)
    if(videoChanged) {
      frameBitmap=null;maskBitmap=null;frameBitmapVideoRevision=""
      currentFrame=0;trimStartFrame=0;trimEndFrame=(p.optInt("frames",1)-1).coerceAtLeast(0)
      taps.clear();localMaskPointsDirty=false;trackedSelection="";serverMaskReady=false
      serverMaskStartFrame=-1;serverMaskEndFrame=-1;serverMaskSha="";approvedMaskSha="";invalidateMaskAttachment()
      clipChoice="";partialTrimConfirmed=false
      invalidateReferenceApproval()
      prefs.edit().putInt("currentFrame",0).putInt("trimStartFrame",trimStartFrame).putInt("trimEndFrame",trimEndFrame).apply()
    }
    currentVideoRevision=nextVideoRevision
    if(projectKey.isNotBlank() && nextVideoRevision.isNotBlank()) prefs.edit().putString("loadedVideoRevision:$projectKey",nextVideoRevision).apply()
    val videoRevision=p.optString("video_revision","")
    val nextChecklistKey=setupDraftKey(projectKey,videoRevision)
    val restoringDraft=nextMediaRevision.isNotBlank() && checklistKeyLoaded!=nextChecklistKey
    currentMediaRevision=p.optString("media_revision","")
    serverMaskSha=p.optString("mask_sha256","")
    serverMaskReady=p.optBoolean("mask_ready",false)
    serverMaskStartFrame=p.optInt("mask_start_frame",-1)
    serverMaskEndFrame=p.optInt("mask_end_frame",-1)
    serverMaskCorrectionFrames=runCatching { val a=p.getJSONObject("mask_manifest").getJSONArray("correctionFrames");(0 until a.length()).map { a.getInt(it) } }.getOrDefault(emptyList())
    val prepared=p.optJSONObject("prepared_reference")
    val previousPreparedReferenceId=preparedReferenceId
    preparedReferenceId=prepared?.optString("id","")?.takeUnless{it=="null"}.orEmpty()
    preparedReferenceRoute=prepared?.optString("route","")?.takeUnless{it=="null"}.orEmpty()
    preparedReferenceStatus=prepared?.optString("status","")?.takeUnless{it=="null"}.orEmpty().let { status ->
      if(status=="ready" && prepared?.optBoolean("current",false)!=true) "stale" else status
    }
    preparedReferenceError=prepared?.optString("error","")?.takeUnless{it=="null"}.orEmpty()
    preparedReferenceImageSha=prepared?.optString("image_sha256","")?.takeUnless{it=="null"}.orEmpty()
    preparedReferenceMaskSha=prepared?.optString("mask_sha256","")?.takeUnless{it=="null"}.orEmpty()
    preparedReferenceSourceRevision=prepared?.optString("source_revision","")?.takeUnless{it=="null"}.orEmpty()
    if(preparedReferenceStatus!="ready" || preparedReferenceId.isBlank()) { preparedReferenceBitmap=null;preparedReferenceMaskBitmap=null;preparedReferenceSourceBitmap=null;preparedReferenceEditableMaskBitmap=null }
    if(preparedReferenceId.isNotBlank() && (preparedReferenceId!=previousPreparedReferenceId || preparedReferenceStatus=="ready")) {
      val correctionKey="referenceCorrections:$projectKey:$preparedReferenceId"
      val savedCorrections=prefs.getString(correctionKey,null)
      val corrections=runCatching {
        if(savedCorrections!=null) JSONArray(savedCorrections) else prepared?.optJSONObject("transform")?.optJSONArray("correctionPoints")?:JSONArray()
      }.getOrDefault(JSONArray())
      preparedReferencePoints.clear()
      for(i in 0 until corrections.length()) {
        val point=corrections.optJSONObject(i)?:continue
        preparedReferencePoints.add(TapPoint(0,point.optDouble("x").toFloat(),point.optDouble("y").toFloat(),point.optInt("label",1)==1))
      }
      preparedReferenceCorrectionsDirty=prefs.getBoolean("referenceCorrectionsDirty:$projectKey:$preparedReferenceId",false)
      if(preparedReferenceCorrectionsDirty) { approvedReferenceSha="";referenceChoice="";referenceRouteDirty=true }
    }
    val serverApprovedReference=prepared?.optBoolean("approved",false)==true && prepared.optBoolean("current",false)
    val nextReferenceSha=p.optString("reference_sha256","")
    val originalReferenceChanged=originalReferenceSha256.isNotBlank() && originalReferenceSha256!=nextReferenceSha
    if(originalReferenceChanged) {
      referenceBitmap=null;referenceBitmapSha=""
      // Corrections and approval belong to the exact photo they were made on.
      // Never carry them into a replacement photo's preparation.
      if(preparedReferenceRoute=="original") {
        preparedReferencePoints.clear();preparedReferenceBitmap=null;preparedReferenceMaskBitmap=null
        preparedReferenceImageSha="";preparedReferenceMaskSha="";preparedReferenceSourceRevision=""
        preparedReferenceError="";approvedReferenceSha="";referenceChoice=""
      }
    }
    originalReferenceSha256=nextReferenceSha
    guideSha256=p.optString("guide_sha256","")
    guideJobId=p.optString("guide_job_id","")
    val savedGuideSeed=p.optInt("guide_seed",-1)
    if(savedGuideSeed>=0) {
      lastQwenSeed=savedGuideSeed
      if(qwenSeed<=savedGuideSeed) { qwenSeed=if(savedGuideSeed==Int.MAX_VALUE) 0 else savedGuideSeed+1; prefs.edit().putInt("qwenNextSeed",qwenSeed).apply() }
    }
    val key=nextChecklistKey
    var saved=JSONObject()
    if(currentMediaRevision.isNotBlank() && checklistKeyLoaded!=key) {
      saved=runCatching{JSONObject(prefs.getString(key,"{}")?:"{}")}.getOrDefault(JSONObject())
      if(saved.length()==0 && serverMaskSha.isNotBlank()) {
        val compatible=prefs.all.asSequence().filter { (name,value)->
          name.startsWith("setup:$projectKey:") && value is String && name!=key
        }.mapNotNull { (_,value)->runCatching{JSONObject(value as String)}.getOrNull() }
          .firstOrNull { candidate -> candidate.optString("mask")==serverMaskSha }
        if(compatible!=null) { saved=compatible;prefs.edit().putString(key,saved.toString()).apply() }
      }
      clipChoice=saved.optString("clip","")
      faceDecision=saved.optString("face","").let { if(it=="later") "" else it }
      faceChoice=saved.optString("faceModel",prefs.getString("faceChoice","Off")?:"Off")
      faceTargetMode=saved.optString("faceTargetMode","all_female").ifBlank{"all_female"}
      finishingChoice=saved.optString("finish","")
      approvedMaskSha=saved.optString("mask","").takeIf{it==serverMaskSha}?:""
      maskAttachmentSha=saved.optString("maskAttachment","")
      maskAttachmentVideoRevision=saved.optString("maskAttachmentVideoRevision","")
      maskAttachmentMaskSha=saved.optString("maskAttachmentMaskSha","")
      maskAttachmentStartFrame=saved.optInt("maskAttachmentStartFrame",-1)
      maskAttachmentEndFrame=saved.optInt("maskAttachmentEndFrame",-1)
      // Qwen preparation is the normal reference route for new media revisions.
      // A saved choice is preserved; direct-photo rendering stays opt-in.
      showQwen=saved.optBoolean("qwenRequested",true)
      referenceRouteDirty=saved.optBoolean("referenceRouteDirty",false)
      checklistKeyLoaded=key
    }
    val appearanceKey="qwenAppearance:${p.optString("id",projectId)}:$currentMediaRevision"
    if(currentMediaRevision.isNotBlank() && qwenAppearanceKeyLoaded!=appearanceKey) {
      qwenAppearance=prefs.getString(appearanceKey,"")?:""
      qwenAppearanceKeyLoaded=appearanceKey
    }
    if(clipChoice=="full"){trimStartFrame=0;trimEndFrame=(totalFrames-1).coerceAtLeast(0)}
    // Older drafts stored the attachment hash without the clip identity. Reattach
    // those masks once, and discard any attachment bound to a different clip.
    if(maskAttachmentSha.isNotBlank() && (
        maskAttachmentVideoRevision != p.optString("video_revision","") ||
        maskAttachmentMaskSha != serverMaskSha ||
        maskAttachmentStartFrame != trimStartFrame ||
        maskAttachmentEndFrame != trimEndFrame
      )) invalidateMaskAttachment()
    val approved=p.optString("guide_choice","").takeUnless{it=="null"}?:""
    val hasGuide=p.optString("guide_path").isNotBlank() && p.optString("guide_path")!="null"
    // The server owns completed artifacts. Restore the Qwen review even when the
    // phone's saved wizard choice predates the guide job (for example after resume).
    if(shouldRestorePendingGuide(hasGuide,p.optString("guide_media_revision"),currentMediaRevision,approved,referenceRouteDirty)) { showQwen=true; qwenReviewTab=2 }
    if(restoringDraft && !referenceRouteDirty && serverApprovedReference) {
      // The server's approval is authoritative on initial project/revision
      // restore. Later refreshes must preserve a deliberate route change.
      approvedReferenceSha=preparedReferenceImageSha
      referenceChoice=preparedReferenceRoute
      showQwen=preparedReferenceRoute=="guide"
    } else if(referenceRouteDirty) {
      approvedReferenceSha=""
      referenceChoice=""
    } else if(serverApprovedReference) {
      approvedReferenceSha=preparedReferenceImageSha
      referenceChoice=preparedReferenceRoute
      showQwen=preparedReferenceRoute=="guide"
    } else {
      approvedReferenceSha=""
      referenceChoice=""
    }
  }
  fun outputArtifact(p:JSONObject,kind:String):JSONObject? {
    val rows=p.optJSONArray("output_artifacts")?:return null
    val artifacts=(0 until rows.length()).mapNotNull{rows.optJSONObject(it)}
    val raw=artifacts.firstOrNull{it.optString("kind")=="raw"}
    return if(kind=="raw") raw else artifacts.firstOrNull{it.optString("kind")==kind && it.optString("source_artifact_id")==raw?.optString("id")}
  }
  fun outputArtifactId(p:JSONObject,kind:String):String = outputArtifact(p,kind)?.optString("id").orEmpty()
  fun resultItems(p:JSONObject):List<JSONObject> {
    val rows=p.optJSONArray("output_artifacts")?:JSONArray()
    val artifacts=(0 until rows.length()).mapNotNull{rows.optJSONObject(it)}
    val rawRows=artifacts.filter{it.optString("kind")=="raw"}
    if(rawRows.isEmpty()) {
      val legacy=p.optString("raw_path")
      return if(legacy.isBlank()||legacy=="null") emptyList() else listOf(JSONObject().put("projectId",p.optString("id")).put("name",p.optString("name")).put("raw",legacy).put("face",p.optString("face_path")).put("upscaled",p.optString("upscale_path")).put("rawCreated",p.optDouble("created",0.0)))
    }
    return rawRows.map { raw ->
      val rawId=raw.optString("id")
      val face=artifacts.firstOrNull{it.optString("kind")=="face"&&it.optString("source_artifact_id")==rawId}
      val upscale=artifacts.firstOrNull{it.optString("kind")=="upscaled"&&it.optString("source_artifact_id")==rawId}
      JSONObject().put("projectId",p.optString("id")).put("name",p.optString("name")).put("raw",raw.optString("path")).put("face",face?.optString("path").orEmpty()).put("upscaled",upscale?.optString("path").orEmpty())
        .put("rawArtifactId",rawId).put("rawSha256",raw.optString("sha256")).put("rawCreated",raw.optDouble("created",0.0)).put("requestedFaceModel",raw.optString("requestedFaceModel").takeUnless{it=="null"}.orEmpty()).put("requestedSourceFace",raw.optBoolean("requestedSourceFace",false)).put("requestedFaceTargetMode",raw.optString("requestedFaceTargetMode","selected_actor")).put("requestedUpscale",raw.optBoolean("requestedUpscale",false)).put("faceScanId",raw.optString("faceScanId"))
        .put("faceArtifactId",face?.optString("id").orEmpty()).put("faceSha256",face?.optString("sha256").orEmpty()).put("upscaledArtifactId",upscale?.optString("id").orEmpty()).put("upscaledSha256",upscale?.optString("sha256").orEmpty()).put("upscaledFromFace",upscale!=null && upscale.optString("inputArtifactId").isNotBlank() && upscale.optString("inputArtifactId")!=rawId)
        .put("rawIntegrityOk",raw.optBoolean("integrityOk",true)).put("rawIntegrityMessage",raw.optString("integrityMessage"))
        .put("faceIntegrityOk",face?.optBoolean("integrityOk",true)?:true).put("faceIntegrityMessage",face?.optString("integrityMessage").orEmpty())
        .put("upscaledIntegrityOk",upscale?.optBoolean("integrityOk",true)?:true).put("upscaledIntegrityMessage",upscale?.optString("integrityMessage").orEmpty())
    }
  }
  fun referenceApprovalPayload(choice:String):JSONObject {
    val selectedSha=if(choice=="guide") guideSha256 else originalReferenceSha256
    return JSONObject().put("choice",choice).put("mediaRevision",currentMediaRevision)
      .put("referenceSha256",selectedSha).put("guideSha256",if(choice=="guide") guideSha256 else "")
      .put("guideJobId",if(choice=="guide") guideJobId else "")
  }
  suspend fun cachedProjectAsset(requestedProject:String,key:String,route:String):ByteArray = withContext(Dispatchers.IO) {
    val cache=BackgroundOperationStore.cacheFile(context,requestedProject,key)
    if(cache.isFile && cache.length()>0) cache.readBytes() else StudioApi.request(endpoint,token,"GET",route).also { bytes ->
      BackgroundOperationStore.cacheBytes(context,requestedProject,key,bytes)
    }
  }
  suspend fun loadPreparedReferenceAssets() {
    val id=preparedReferenceId
    val requestedProject=projectId
    val requestedImageSha=preparedReferenceImageSha
    val requestedMaskSha=preparedReferenceMaskSha
    if(id.isBlank() || preparedReferenceStatus!="ready" || preparedReferenceImageSha.isBlank() || preparedReferenceMaskSha.isBlank()) return
    val imageBytes=cachedProjectAsset(requestedProject,"prepared:$id:image","/api/v1/projects/$requestedProject/prepared-references/$id/image")
    val maskBytes=cachedProjectAsset(requestedProject,"prepared:$id:mask","/api/v1/projects/$requestedProject/prepared-references/$id/mask")
    val image=decodeStudioImage(imageBytes);val mask=decodeStudioImage(maskBytes)
    val sourceBytes=runCatching { cachedProjectAsset(requestedProject,"prepared:$id:source","/api/v1/projects/$requestedProject/prepared-references/$id/source") }.getOrNull()
    val editableMaskBytes=runCatching { cachedProjectAsset(requestedProject,"prepared:$id:editable-mask","/api/v1/projects/$requestedProject/prepared-references/$id/editable-mask") }.getOrNull()
    val source=sourceBytes?.let { decodeStudioImage(it) }
    val editableMask=editableMaskBytes?.let { decodeStudioImage(it) }
    if(id==preparedReferenceId && projectId==requestedProject && requestedImageSha==preparedReferenceImageSha && requestedMaskSha==preparedReferenceMaskSha) {
      preparedReferenceBitmap=image
      preparedReferenceMaskBitmap=mask
      preparedReferenceSourceBitmap=source
      preparedReferenceEditableMaskBitmap=editableMask
      if(source==null || editableMask==null) preparedReferenceEditorMode=false
    }
  }
  fun qwenRequest(seed:Int):JSONObject {
    if(qwenFrameRotation!=0 && !qwenRotationSupported) error("Update the PC companion before using frame rotation.")
    val request=JSONObject().put("frame",currentFrame).put("seed",seed).put("rotationDegrees",qwenFrameRotation)
    val appearance=qwenAppearance.trim()
    if(appearance.isNotBlank()) request.put("prompt", "Use the driving frame as the scene, pose, framing and position. Replace its person with the person shown in the appearance reference. Preserve the reference person's recognizable face, hair, body and clothes. Make one integrated person in the driving scene, with no extra or duplicated person. Appearance details from the user: $appearance. Realistic, photoreal.")
    return request
  }
  fun advanceQwenSeed():Int {
    val chosen=qwenSeed
    lastQwenSeed=chosen
    qwenSeed=if(chosen==Int.MAX_VALUE) 0 else chosen+1
    prefs.edit().putInt("qwenNextSeed",qwenSeed).apply()
    return chosen
  }
  fun submitWork(block: suspend () -> Unit) {
    if (busy) return
    busyStartedAtMs=System.currentTimeMillis()
    if(tab==0 && wizardStep==3 && activeJob.isBlank()) {
      activeJobInfo=null;activeJobStartedAtMs=0;activeJobLastUpdateAtMs=0;activeJobLastProgressAtMs=0;activeJobRemainingSeconds=null
    }
    busy = true
    scope.launch {
      try { block() }
      catch (e: CancellationException) { throw e }
      catch (e: Exception) {
        val staleMaskAttachment = e.message?.let {
          it.contains("Send the reviewed mask to this clip again before rendering", ignoreCase = true) ||
            (it.contains("stale_or_conflicting_input", ignoreCase = true) && it.contains("reviewed mask", ignoreCase = true))
        } == true
        if (staleMaskAttachment) {
          invalidateMaskAttachment()
          tab = 0
          wizardStep = 3
          status = "The selected clip changed after the mask was sent. Review Step 3 and send the mask to this clip again, then render."
          actionError = status
          actionRecovery=recoveryGuideFor(status)
          serverState = "PC connected"
          return@launch
        }
        val dnsFailure = generateSequence<Throwable>(e) { it.cause }.any { it is UnknownHostException } ||
          e.message?.contains("Unable to resolve host", ignoreCase = true) == true
        if (dnsFailure) {
          serverState = "Waiting for Tailscale"
          status = "Phone DNS could not resolve the PC. Reconnecting; tap the interrupted action again to resume."
          actionError = status
          actionRecovery=(e as? StudioApiException)?.recoveryGuide ?: recoveryGuideFor(status)
          connectionRefresh++
        } else {
          status = e.message ?: e.toString()
          actionError = status
          actionRecovery=(e as? StudioApiException)?.recoveryGuide ?: recoveryGuideFor(status)
        }
      }
      finally { busy = false }
    }
  }
  fun submitResultWork(key:String,block:suspend () -> Unit) {
    if(resultBusy[key]==true) return
    resultBusy[key]=true
    scope.launch {
      try { block() }
      catch(e:CancellationException) { throw e }
      catch(e:Exception) {
        val message=e.message ?: "This result could not be opened. Try again."
        resultMessages[key]=message
        resultRecoveryByArtifact[key]=(e as? StudioApiException)?.recoveryGuide ?: recoveryGuideFor(message)
      }
      finally { resultBusy[key]=false }
    }
  }
  suspend fun awaitTransfer(operation:JSONObject,publishGlobalStatus:Boolean=true,onProgress:(JSONObject)->Unit={}):JSONObject {
    val id=operation.optString("id")
    var restored=false
    var lastScheduleCheck=0L
    while(true) {
      var current=BackgroundOperationStore.get(context,id)
      if(current==null && !restored) {
        // Activity/process recreation can race the local journal. Re-enqueue
        // this exact immutable intent and ID; it cannot create a new upload.
        current=BackgroundTransferScheduler.enqueue(context,JSONObject(operation.toString()).put("id",id))
        restored=true
      }
      current ?: error("Upload status could not be restored. Your PC media is unchanged; return to Step 1 and retry the same selected file.")
      val now=System.currentTimeMillis()
      if(current.optString("state") in listOf("queued","running","reconnecting") && now-lastScheduleCheck>=5_000L) {
        // Reconcile an operation whose Android worker was killed while this
        // screen remained alive. The scheduler reuses this immutable ID/key.
        current=BackgroundTransferScheduler.enqueue(context,JSONObject(current.toString()).put("id",id))
        lastScheduleCheck=now
      }
      val sent=current.optLong("transferredBytes",0L);val total=current.optLong("totalBytes",current.optLong("sizeBytes",0L))
      val label=current.optString("label","Transfer")
      if(publishGlobalStatus) status=when {
        current.optString("state")=="queued" -> current.optString("message").ifBlank { "$label · waiting for Android to start" }
        current.optString("state")=="reconnecting" -> "$label · reconnecting to the PC"
        current.optString("phase")=="staging" -> "$label · preparing on this phone"
        total>0 -> "$label · ${sent/1024/1024} of ${total/1024/1024} MB"
        else -> current.optString("message", "$label in progress")
      }
      onProgress(current)
      when(current.optString("state")) {
        "complete" -> return current
        "failed","canceled" -> error(current.optString("message").ifBlank { "$label did not complete" })
      }
      delay(750)
    }
  }
  fun requestNotificationPermissionForWork() {
    if(android.os.Build.VERSION.SDK_INT>=33 && !prefs.getBoolean("notificationPermissionPrompted",false)) {
      prefs.edit().putBoolean("notificationPermissionPrompted",true).apply()
      notificationPermissionLauncher.launch(android.Manifest.permission.POST_NOTIFICATIONS)
    }
  }
  fun monitorQueuedJob(project:String,jobId:String) {
    requestNotificationPermissionForWork()
    val operation=BackgroundOperationStore.newMonitor(context,endpoint,project,jobId)
    if(operation.optString("state") !in listOf("complete","failed","blocked","canceled","interrupted"))
      BackgroundSyncService.startMonitor(context,operation.optString("id"))
  }
  suspend fun downloadResult(project:String,cardKey:String,kind:String,path:String,artifactId:String,sha256:String,saveUri:String=""):File {
    if(path.isBlank() || path=="null") error("This video version is not available yet.")
    if(artifactId.isBlank()) {
      val current=api("GET","/api/v1/projects/$project")
      val currentPath=when(kind){"face"->current.optString("face_path");"upscaled"->current.optString("upscale_path");else->current.optString("raw_path")}
      if(currentPath!=path) error("This older result changed. Refresh Results before opening it.")
    }
    val file=File(context.getExternalFilesDir(android.os.Environment.DIRECTORY_MOVIES),resultDownloadFileName(project,kind,artifactId.ifBlank{path}))
    val route=if(artifactId.isNotBlank()) "/api/v1/output-artifacts/$artifactId/file" else "/api/v1/projects/$project/result/$kind"
    requestNotificationPermissionForWork()
    val saveDestinationHash=MessageDigest.getInstance("SHA-256").digest(saveUri.toByteArray()).joinToString("") { "%02x".format(it) }
    val intentKey="download:${artifactId.ifBlank { path }}:$sha256:$saveDestinationHash"
    val operation=BackgroundTransferScheduler.enqueue(context,JSONObject().put("type","transfer").put("transferKind","download")
      .put("endpoint",endpoint).put("projectId",project).put("route",route).put("targetPath",file.absolutePath)
      .put("expectedSha256",sha256).put("saveUri",saveUri).put("intentKey",intentKey).put("label",if(saveUri.isNotBlank())"Saving video" else "Downloading video"))
    awaitTransfer(operation)
    resultMessages[cardKey]=if(saveUri.isNotBlank())"Video saved to your selected location." else "Download ready on this phone."
    return file
  }
  fun recoverMissingCompanionProject(missingId:String) {
    if(missingId.isBlank() || projectId!=missingId) return
    BackgroundOperationStore.cancelUploadsForProject(context,missingId,"The PC project database was reset; this upload belongs to the removed project.")
    val keepReference=pendingReferenceUpload && referenceUri!=null
    val keepVideo=pendingVideoUpload && videoUri!=null
    projectId=""
    resetSetupDecisions()
    mediaReady=false
    currentFrame=0;totalFrames=1;trimStartFrame=0;trimEndFrame=0;mediaFps=23.976f
    frameBitmap=null;frameBitmapVideoRevision="";maskBitmap=null;guideBitmap=null
    serverMaskCorrectionFrames=emptyList();serverMaskStartFrame=-1;serverMaskEndFrame=-1;trackedSelection=""
    localMaskPointsDirty=false;maskPointsSaveState="Saved";taps.clear()
    currentVideoRevision="";currentMediaRevision="";approvedReferenceSha="";approvedMaskSha="";serverMaskSha=""
    originalReferenceSha256="";referenceBitmapSha="";guideJobId="";guideSha256=""
    activeJob="";activeJobInfo=null
    invalidateMaskAttachment();invalidateReferenceApproval()
    if(!keepReference) { referenceUri=null;referenceStagedPath="";referenceBitmap=null;referenceStaging=false }
    if(!keepVideo) { videoUri=null;videoStagedPath="";videoStaging=false }
    pendingReferenceUpload=keepReference;pendingVideoUpload=keepVideo
    prefs.edit().remove("projectId").remove("activeJobId").remove("activeJobProjectId")
      .remove("pendingMaskPreviewKey").remove("pendingMaskPreviewKeyIntent").remove("pendingTrackMaskKey").remove("pendingTrackMaskKeyIntent")
      .remove("pendingMaskRoute").remove("pendingMaskProjectId").remove("pendingMaskVideoRevision").remove("pendingMaskPoints")
      .remove("pendingMaskStartFrame").remove("pendingMaskEndFrame")
      .remove("pendingReferenceFingerprint").remove("pendingReferenceKey").remove("pendingReferenceProjectId").remove("pendingReferenceBody")
      .remove("pendingRenderFingerprint").remove("pendingRenderKey").remove("pendingRenderProjectId").remove("pendingRenderBody")
      .remove("trimStartFrame").remove("trimEndFrame").remove("currentFrame")
      .remove("pendingUploadKey:reference").remove("pendingUploadKey:video")
      .putBoolean("pendingReferenceUpload",keepReference).putBoolean("pendingVideoUpload",keepVideo)
      .putBoolean("mediaSelectionPending",keepReference||keepVideo)
      .apply()
    if(!keepReference) prefs.edit().remove("referenceUri").remove("selectedMediaPath:reference").apply()
    if(!keepVideo) prefs.edit().remove("videoUri").remove("selectedMediaPath:video").apply()
    status=if(keepReference||keepVideo)
      "The PC project was reset. Your selected phone file is kept; upload it to create a fresh project."
    else "The PC project was reset. Choose the photo and video again to create a fresh project. Your phone files were not changed."
    actionError=""
  }
  val saveVideo=rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("video/mp4")) { uri ->
    val pending=runCatching { JSONObject(prefs.getString("pendingVideoSave","")?:"") }.getOrNull()
    prefs.edit().remove("pendingVideoSave").apply()
    if(uri!=null && pending!=null) {
      runCatching { context.contentResolver.takePersistableUriPermission(uri,Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION) }
      val cardKey=pending.optString("cardKey")
      submitResultWork(cardKey) {
        downloadResult(pending.getString("project"),cardKey,pending.getString("kind"),pending.getString("path"),pending.optString("artifactId"),pending.optString("sha256"),uri.toString())
        resultMessages[cardKey]="Video saved to your selected location."
      }
    }
  }
  suspend fun uploadSelected(role:String,requestedRevision:String) {
    require(role in listOf("reference","video")) { "Choose a reference photo or driving video." }
    if(mediaUploadMutex.isLocked && selectedMediaRevision(role)==requestedRevision) setMediaUploadState(role,"queued")
    mediaUploadMutex.withLock {
      var revision=requestedRevision
      if(selectedMediaRevision(role)!=revision) return
      if(role=="reference" && referenceReplaceConfirmation || role=="video" && videoReplaceConfirmation)
        error("Confirm this replacement before uploading.")
      if(role=="reference" && referenceStaging || role=="video" && videoStaging)
        error("The selected file is still being saved on this phone.")
      var uri=if(role=="reference") referenceUri else videoUri
      var sourcePath=if(role=="reference") referenceStagedPath else videoStagedPath
      if(uri==null || sourcePath.isBlank() || !File(sourcePath).isFile)
        error("The selected file is not ready. Choose it again or retry staging.")
      if(token.isBlank()) error("Set the pairing token in Connection settings.")

      val priorProject=projectId
      if(priorProject.isNotBlank()) {
        val projects=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/projects").decodeToString())}
        val exists=(0 until projects.length()).any{projects.optJSONObject(it)?.optString("id")==priorProject}
        if(!exists) {
          recoverMissingCompanionProject(priorProject)
          revision=UUID.randomUUID().toString()
          prefs.edit().putString("pendingUploadKey:$role",revision).apply()
          setMediaUploadState(role,"ready")
          uri=if(role=="reference")referenceUri else videoUri
          sourcePath=if(role=="reference")referenceStagedPath else videoStagedPath
        }
      }
      if(selectedMediaRevision(role)!=revision) return
      if(projectId.isBlank()) {
        val created=withContext(Dispatchers.IO){api("POST","/api/v1/projects",JSONObject().put("name",projectName))}
        projectId=created.getString("id")
        prefs.edit().putString("projectId",projectId).apply()
      }
      val projectSnapshot=projectId
      val roleUri=uri ?: error("Choose the selected media again.")
      val rolePath=sourcePath
      val metadata=withContext(Dispatchers.IO){runCatching{inspectSelectedMedia(context,roleUri,role)}.getOrNull()}
      val selectionPreview=if(role=="reference")pendingReferenceBitmap else pendingVideoBitmap
      val displayName=if(role=="reference")referenceSelectionName else videoSelectionName
      val resolver=context.contentResolver
      val mime=resolver.getType(roleUri).orEmpty().substringAfter('/').substringBefore(';')
      val fallbackExtension=when {
        role=="reference" -> if(mime in listOf("png","webp","jpeg")) mime else "jpg"
        mime=="quicktime" -> "mov"
        mime in listOf("mp4","mov","mkv","webm","avi") -> mime
        else -> "mp4"
      }
      val allowedExtensions=if(role=="reference") setOf("png","jpg","jpeg","webp") else setOf("mp4","mov","mkv","webm","avi")
      val originalExtension=File(displayName).extension.lowercase()
      val filename=if(originalExtension in allowedExtensions) displayName else "${if(role=="reference")"reference" else "driver"}.$fallbackExtension"
      val size=if(role=="reference")referenceSelectionBytes else videoSelectionBytes
      val sizeBytes=if(size>0L)size else File(rolePath).length()
      requestNotificationPermissionForWork()
      val transfer=BackgroundTransferScheduler.enqueue(context,JSONObject().put("type","transfer").put("transferKind","upload")
        .put("endpoint",endpoint).put("projectId",projectSnapshot).put("role",role).put("filename",filename)
        .put("sourceUri",roleUri.toString()).put("sourcePath",rolePath).put("selectionRevision",revision)
        .put("resumable",resumableUploadsSupported).put("sizeBytes",sizeBytes).put("intentKey",revision)
        .put("label",if(role=="video")"Uploading video" else "Uploading reference"))
      if(role=="reference") referenceTransferOperationId=transfer.optString("id") else videoTransferOperationId=transfer.optString("id")
      setMediaUploadState(role,if(transfer.optString("state")=="queued")"queued" else "uploading")
      val done=awaitTransfer(transfer,publishGlobalStatus=false) { current ->
        if(selectedMediaRevision(role)==revision) {
          val mapped=when(current.optString("state")) {
            "queued" -> "queued"
            "reconnecting" -> "waiting"
            "failed" -> "failed"
            "canceled" -> "canceled"
            else -> if(current.optString("phase")=="staging")"staging" else "uploading"
          }
          val previous=if(role=="reference")referenceUploadState else videoUploadState
          if(previous!=mapped) setMediaUploadState(role,mapped)
          if(role=="reference") {
            referenceTransferOperationId=current.optString("id")
            referenceTransferredBytes=current.optLong("transferredBytes",0L);referenceTransferTotalBytes=current.optLong("totalBytes",sizeBytes)
          } else {
            videoTransferOperationId=current.optString("id")
            videoTransferredBytes=current.optLong("transferredBytes",0L);videoTransferTotalBytes=current.optLong("totalBytes",sizeBytes)
          }
        }
      }
      val result=done.optString("resultJson")
      if(result.isBlank()) error("The PC did not confirm the uploaded media.")
      val confirmed=JSONObject(result)
      if(confirmed.optString("role").isNotBlank() && confirmed.optString("role")!=role)
        error("The PC confirmed an upload for a different media role.")
      if(confirmed.optJSONObject("project")==null) error("The PC did not confirm the saved project media.")
      val installed=withContext(Dispatchers.IO){api("GET","/api/v1/projects/$projectSnapshot")}
      // A late operation may finish after the user switched projects or picked
      // a newer file for the same role. Its PC result belongs to the captured
      // intent; it must never repaint the current project/card.
      if(projectId!=projectSnapshot || selectedMediaRevision(role)!=revision) return@withLock
      if(role=="reference") {
        referenceSavedOnPc=true;referenceSavedName=filename;referenceSavedBytes=sizeBytes;referencePreviewUnavailable=false
        prefs.edit().putString("savedName:reference",filename).putLong("savedBytes:reference",sizeBytes).apply()
        invalidateReferenceApproval()
      } else {
        videoSavedOnPc=true;videoSavedName=filename;videoSavedBytes=sizeBytes
        videoSavedWidth=metadata?.width?.takeIf{it>0}?:installed.optInt("width",0)
        videoSavedHeight=metadata?.height?.takeIf{it>0}?:installed.optInt("height",0)
        prefs.edit().putString("savedName:video",filename).putLong("savedBytes:video",sizeBytes).apply()
        totalFrames=installed.optInt("frames",1).coerceAtLeast(1);mediaFps=installed.optDouble("fps",23.976).toFloat()
        trimStartFrame=0;trimEndFrame=totalFrames-1;currentFrame=0
        prefs.edit().putInt("trimStartFrame",0).putInt("trimEndFrame",trimEndFrame).putInt("currentFrame",0).apply()
        frameBitmap=null;frameBitmapVideoRevision="";currentVideoRevision="";maskBitmap=null;serverMaskReady=false
        serverMaskStartFrame=-1;serverMaskEndFrame=-1;serverMaskSha="";trackedSelection="";localMaskPointsDirty=false
        taps.clear();approvedMaskSha="";invalidateMaskAttachment();clipChoice="";partialTrimConfirmed=false
        invalidateReferenceApproval()
      }
      if(projectId==projectSnapshot) loadChecklist(installed)
      val currentSha=if(role=="reference")installed.optString("reference_sha256","") else installed.optString("video_revision","")
      if(role=="reference") {
        val fallbackBitmap=selectionPreview
        val preview=runCatching {
          val bytes=cachedProjectAsset(projectSnapshot,uploadedReferenceCacheKey(currentSha),"/api/v1/projects/$projectSnapshot/result/reference?sha256=$currentSha")
          decodeStudioImage(bytes)
        }.getOrNull()
        if(projectId==projectSnapshot && installed.optString("reference_sha256")==currentSha) {
          referenceBitmap=preview?:fallbackBitmap
          referenceBitmapSha=currentSha
          referencePreviewUnavailable=preview==null
        }
      } else {
        val fallbackBitmap=selectionPreview
        val preview=runCatching {
          val bytes=withContext(Dispatchers.IO){StudioApi.request(endpoint,token,"GET","/api/v1/projects/$projectSnapshot/frame/0")}
          decodeStudioImage(bytes)
        }.getOrNull()
        if(projectId==projectSnapshot && installed.optString("video_revision")==currentSha) {
          if(preview!=null) { frameBitmap=preview;frameBitmapVideoRevision=currentSha }
          else if(fallbackBitmap!=null) { frameBitmap=fallbackBitmap;frameBitmapVideoRevision=currentSha }
          videoPreviewUnavailable=preview==null
        }
      }
      mediaReady=installed.optString("reference_path").let{it.isNotBlank()&&it!="null"} && installed.optString("video_path").let{it.isNotBlank()&&it!="null"}
      val selectionStillCurrent=selectedMediaRevision(role)==revision
      if(selectionStillCurrent) clearPendingMediaSelection(role,revision)
      if(projectId==projectSnapshot) {
        status=when {
          !selectionStillCurrent && role=="reference" -> "Earlier photo upload saved on the PC. Your newer photo is still selected."
          !selectionStillCurrent && role=="video" -> "Earlier video upload saved on the PC. Your newer video is still selected."
          role=="reference" -> if(referencePreviewUnavailable)"Photo saved on PC · preview unavailable" else "Photo saved on PC."
          else -> if(videoPreviewUnavailable)"Video saved on PC · preview unavailable" else "Video saved on PC."
        }
      }
    }
  }
  fun startMediaUpload(role:String,revision:String) {
    if(revision.isBlank() || activeMediaUploadJobs.containsKey(revision)) return
    if(activeMediaUploadJobs.keys.any{it!=revision} && selectedMediaRevision(role)==revision) setMediaUploadState(role,"queued")
    val task=scope.launch {
      try {
        uploadSelected(role,revision)
      } catch(e:CancellationException) {
        if(selectedMediaRevision(role)==revision) setMediaUploadState(role,"canceled")
        throw e
      } catch(e:Exception) {
        if(selectedMediaRevision(role)==revision) {
          setMediaUploadState(role,if(serverState=="PC connected")"failed" else "waiting")
          status=e.message ?: "Upload failed. Your saved PC media has not been replaced."
          actionError=status
        }
      } finally {
        activeMediaUploadJobs.remove(revision)
      }
    }
    activeMediaUploadJobs[revision]=task
  }
  LaunchedEffect(endpoint,token,serverState,projectId,referenceUri,videoUri,referenceStagedPath,videoStagedPath,
    referenceStaging,videoStaging,pendingReferenceUpload,pendingVideoUpload,referenceReplaceConfirmation,videoReplaceConfirmation,
    referenceUploadState,videoUploadState) {
    if(serverState!="PC connected" || endpoint.isBlank() || token.isBlank()) {
      if(pendingReferenceUpload && referenceUploadState !in listOf("failed","canceled","confirmation")) setMediaUploadState("reference","waiting")
      if(pendingVideoUpload && videoUploadState !in listOf("failed","canceled","confirmation")) setMediaUploadState("video","waiting")
      return@LaunchedEffect
    }
    val candidates=listOf(
      Triple("reference",pendingReferenceUpload,referenceStagedPath to (referenceStaging||referenceReplaceConfirmation)),
      Triple("video",pendingVideoUpload,videoStagedPath to (videoStaging||videoReplaceConfirmation))
    )
    candidates.forEach { (role,pending,readiness) ->
      val (path,blocked)=readiness
      val revision=selectedMediaRevision(role)
      val uri=if(role=="reference")referenceUri else videoUri
      val state=if(role=="reference")referenceUploadState else videoUploadState
      val active=revision.isNotBlank() && activeMediaUploadJobs.containsKey(revision)
      val resumable=state in listOf("ready","queued","uploading","waiting")
      if(uri!=null && (shouldAutoStartMediaUpload(pending,!blocked,path.isNotBlank()&&File(path).isFile,false,state.ifBlank{"ready"}) ||
        (pending && !blocked && path.isNotBlank() && File(path).isFile && resumable))) {
        if(!active) startMediaUpload(role,revision)
      }
    }
  }
  suspend fun savePoints(points: List<TapPoint> = taps.toList(), projectSnapshot: String = projectId, videoSnapshot: String = currentVideoRevision) {
    if (projectSnapshot.isBlank() || videoSnapshot.isBlank()) error("Wait for the current video to finish loading before saving its points.")
    val array = JSONArray(); points.forEach { array.put(it.json()) }
    maskPointWriteMutex.withLock {
      withContext(Dispatchers.IO) { StudioApi.request(endpoint, token, "POST", "/api/v1/projects/$projectSnapshot/mask-points", array.toString().toByteArray(), extra = mapOf("X-Scail-Video-Revision" to videoSnapshot)) }
    }
  }
  LaunchedEffect(projectId,currentVideoRevision,selectionSignature,localMaskPointsDirty,endpoint,token) {
    if(projectId.isNotBlank() && endpoint.isNotBlank() && token.isNotBlank() && localMaskPointsDirty) {
      val pointSignature=selectionSignature
      val projectSnapshot=projectId
      val videoSnapshot=currentVideoRevision
      val pointsSnapshot=taps.toList()
      delay(300)
      if(projectId==projectSnapshot && currentVideoRevision==videoSnapshot && videoSnapshot.isNotBlank() && selectionSignature==pointSignature && localMaskPointsDirty) {
        maskPointsSaveState="Saving ${pointsSnapshot.size} correction points…"
        try {
          savePoints(pointsSnapshot,projectSnapshot,videoSnapshot)
          if(projectId==projectSnapshot && currentVideoRevision==videoSnapshot && selectionSignature==pointSignature) {
            localMaskPointsDirty=false
            maskPointsSaveState="${pointsSnapshot.size} correction points saved"
          }
        } catch (_: Exception) {
          if(projectId==projectSnapshot && currentVideoRevision==videoSnapshot && selectionSignature==pointSignature) maskPointsSaveState="Could not save correction points · retry with Build mask"
        }
      }
    }
  }
  suspend fun pollJob(jobId: String) {
    val jobProjectId=projectId
    requestNotificationPermissionForWork()
    val operation=BackgroundOperationStore.newMonitor(context,endpoint,jobProjectId,jobId)
    if(operation.optString("state") !in listOf("complete","failed","blocked","canceled","interrupted")) {
      BackgroundSyncService.startMonitor(context,operation.optString("id"))
    }
    activeJob = jobId
    activeJobStartedAtMs=System.currentTimeMillis()
    activeJobLastUpdateAtMs=activeJobStartedAtMs
    activeJobLastProgressAtMs=0
    activeJobRemainingSeconds=null
    activeJobInfo=JSONObject().put("id",jobId).put("status","running").put("kind","working")
      .put("stage","starting").put("progress",0.0).put("message","Connecting to the PC worker")
    prefs.edit().putString("activeJobId", jobId).putString("activeJobProjectId", jobProjectId).apply()
    var completedKind = operation.optString("rootKind")
    var terminalMessage = ""
    var observedStage=""
    var observedFrame=0
    var observedAtMs=0L
    var directCheckAtMs=0L
    while (true) {
      var saved=BackgroundOperationStore.get(context,operation.optString("id"))
      if(saved==null || saved.optString("state")=="deferred") {
        // Android may end a long-running service. The PC job remains authoritative;
        // resume phone synchronization only while the user has reopened the app.
        if(appInForeground) {
          saved=BackgroundOperationStore.get(context,operation.optString("id"))
          if(saved?.optString("state")=="deferred") {
            BackgroundOperationStore.update(context,operation.optString("id")) { put("state","queued") }
            BackgroundSyncService.startMonitor(context,operation.optString("id"))
          }
        }
      }
      var job=runCatching { JSONObject(saved?.optString("currentJobJson").orEmpty()) }.getOrNull() ?: JSONObject()
      var state=saved?.optString("state").orEmpty()
      val checkNow=System.currentTimeMillis()
      val lastSync=saved?.optLong("lastSyncAt",0L)?:0L
      if ((saved==null || lastSync==0L || checkNow-lastSync>10000L) && checkNow-directCheckAtMs>=5000L) {
        directCheckAtMs=checkNow
        // A killed/stalled service or a pruned journal row must not strand the
        // editor at 0%. The PC job is authoritative for standalone stages.
        val direct=runCatching { withContext(Dispatchers.IO) { api("GET","/api/v1/jobs/$jobId") }.optJSONObject("job") }.getOrNull()
        if(direct!=null && isStandaloneCreationJob(direct.optString("kind"))) {
          job=direct
          val remoteState=direct.optString("status")
          if(remoteState in listOf("complete","failed","blocked","canceled","interrupted")) {
            state=remoteState
            BackgroundOperationStore.update(context,operation.optString("id")) {
              put("state",remoteState).put("currentJobJson",direct.toString()).put("rootKind",direct.optString("kind"))
                .put("message",direct.optString("message")).put("lastSyncAt",checkNow).put("finishedAt",checkNow)
            }
          }
        }
      }
      if(isStandaloneCreationJob(job.optString("kind")) && job.optString("status") in listOf("complete","failed","blocked","canceled","interrupted")) {
        // Standalone creation stages have no implicit finishing child.
        state=job.optString("status")
      }
      if(state=="syncing" && job.optString("status")=="complete") {
        // Older app versions could leave completed work in optional asset sync.
        state="complete"
      }
      completedKind=saved?.optString("rootKind").orEmpty().ifBlank { completedKind }
      if(completedKind.isBlank()) completedKind=job.optString("kind")
      val stage=saved?.optString("stage").orEmpty().ifBlank { job.optString("stage","starting") }
      val message=withoutEmbeddedEta(saved?.optString("message").orEmpty().ifBlank { job.optString("message","Connecting to the PC worker") })
      status = if(state=="reconnecting") "Reconnecting · $message" else "$stage: $message"
      progress = saved?.optDouble("progress",job.optDouble("progress",0.0))?.toFloat() ?: 0f
      if(job.length()>0) activeJobInfo=job
      val now=System.currentTimeMillis()
      val started=job.optDouble("started",0.0)
      if(started>0) activeJobStartedAtMs=(started*1000.0).toLong()
      val synced=saved?.optLong("lastSyncAt",0L)?:0L
      if(synced>0) activeJobLastUpdateAtMs=synced
      val frameProgress=parseMeasuredProgress(message)
      if(frameProgress!=null) {
        if(stage==observedStage && frameProgress.current>observedFrame) {
          activeJobRemainingSeconds=estimateFrameRemainingSeconds(frameProgress.current,frameProgress.total,observedFrame,(now-observedAtMs).coerceAtLeast(1)/1000.0)
          activeJobLastProgressAtMs=now
        } else if(stage!=observedStage) { activeJobRemainingSeconds=null;activeJobLastProgressAtMs=0 }
        if(stage!=observedStage || frameProgress.current>observedFrame) {
          observedStage=stage;observedFrame=frameProgress.current;observedAtMs=now
        }
      } else if(stage!=observedStage) {
        observedStage=stage;observedFrame=0;observedAtMs=now;activeJobRemainingSeconds=null;activeJobLastProgressAtMs=0
      }
      if(state=="interrupted") {
        activeJob="";prefs.edit().remove("activeJobId").remove("activeJobProjectId").apply();showJobProgressDetails=false
        throw IllegalStateException(job.optString("message").ifBlank { "The PC is checking an interrupted worker. Open Jobs for details." })
      }
      if (state in listOf("complete", "failed", "blocked", "canceled")) {
        terminalMessage=job.optString("message").ifBlank { saved?.optString("message").orEmpty() }
        activeJob = ""
        prefs.edit().remove("activeJobId").remove("activeJobProjectId").apply()
        showJobProgressDetails = false
        if (state in listOf("failed", "blocked", "canceled"))
          throw IllegalStateException(job.optString("error").ifBlank { saved?.optString("message").orEmpty().ifBlank { job.optString("message").ifBlank { "Job $state" } } })
        break
      }
      delay(750)
    }
    withContext(Dispatchers.IO) { api("GET", "/api/v1/projects/$jobProjectId") }.let { p ->
      if(projectId!=jobProjectId) {
        results=(resultItems(p)+results.filter{it.optString("projectId")!=jobProjectId}).sortedByDescending{it.optDouble("rawCreated",0.0)}
        return
      }
      loadChecklist(p)
      if(completedKind=="reference_prepare") {
        status="Reference preparation finished. Loading its image and mask for review."
      }
      if(completedKind=="track") { approvedMaskSha="";maskAttachmentSha="" }
      if (completedKind in listOf("mask_preview", "track") && p.optString("video_path").isNotBlank()) {
        val previewFrame=if(completedKind=="mask_preview") prefs.getInt("maskPreviewFrame:$jobId",currentFrame) else currentFrame
        val finishedKind=completedKind
        val finishedRevision=currentVideoRevision
        val finishedMaskSha=p.optString("mask_sha256","")
        val finishedSelectionSignature=selectionSignature
        if(previewFrame==currentFrame) maskBitmap=null
        scope.launch {
          val route=if(finishedKind=="mask_preview") "mask-preview-frame" else "mask-frame"
          val artifactQuery=if(finishedKind=="mask_preview")"?jobId=$jobId" else ""
          val mask=withContext(Dispatchers.IO) { runCatching { StudioApi.request(endpoint,token,"GET","/api/v1/projects/$jobProjectId/$route/$previewFrame$artifactQuery") }.getOrNull() }
          val decoded=mask?.let { decodeStudioImage(it) }
          if(projectId==jobProjectId && currentVideoRevision==finishedRevision && currentFrame==previewFrame && selectionSignature==finishedSelectionSignature &&
             (finishedKind!="track" || serverMaskSha==finishedMaskSha)) {
            maskBitmap=decoded
            if(decoded==null) status="Mask job finished. Reconnect to load its saved overlay; the PC job is complete."
            else if(finishedKind=="mask_preview" && terminalMessage.isNotBlank()) status=terminalMessage
          }
        }
        if(completedKind=="mask_preview") prefs.edit().remove("maskPreviewFrame:$jobId").apply()
      }
      // A mask check must not download a potentially large Qwen guide after
      // SAM3 has already completed. Hydrate guide pixels only when the guide
      // itself completed or the user is reviewing the appearance step.
      val shouldHydrateGuide=completedKind in listOf("qwen","reference_prepare") || wizardStep==4
      if (shouldHydrateGuide && p.has("guide_path") && !p.isNull("guide_path") && guideSha256.isNotBlank() && p.optString("guide_media_revision")==currentMediaRevision) {
        val requestedGuideSha=guideSha256;val requestedGuideJob=guideJobId;val requestedMediaRevision=currentMediaRevision
        scope.launch {
          val image=runCatching { cachedProjectAsset(jobProjectId,"guide:$requestedGuideSha","/api/v1/projects/$jobProjectId/result/guide?sha256=$requestedGuideSha") }.getOrNull()
          val decoded=image?.let { decodeStudioImage(it) }
          if(projectId==jobProjectId && currentMediaRevision==requestedMediaRevision && guideSha256==requestedGuideSha && guideJobId==requestedGuideJob) {
            guideBitmap=decoded
            if(decoded==null) status="Qwen finished, but its guide could not be loaded. Reconnect to load the saved guide."
          }
        }
      } else if (completedKind=="qwen" || p.isNull("guide_path")) {
        guideBitmap=null
      }
      serverMaskReady=p.optBoolean("mask_ready",false)
      serverMaskStartFrame=p.optInt("mask_start_frame",-1)
      serverMaskEndFrame=p.optInt("mask_end_frame",-1)
      serverMaskCorrectionFrames=runCatching { val a=p.getJSONObject("mask_manifest").getJSONArray("correctionFrames");(0 until a.length()).map { a.getInt(it) } }.getOrDefault(emptyList())
      if(serverMaskReady) trackedSelection=taps.joinToString("|") { "${it.frame}:${it.x}:${it.y}:${it.include}" }
      if(completedKind in listOf("track","mask_preview")) localMaskPointsDirty=false
      if(isStandaloneCreationJob(completedKind)) activeJobInfo=null
      if(completedKind=="qwen") { referenceChoice="";qwenReviewTab=2;status="Qwen result ready. Inspect it, then choose Use Qwen result or Use original photo." }
      val raw = p.optString("raw_path", "")
      if (raw.isNotBlank() && raw != "null") results=(resultItems(p)+results.filter{it.optString("projectId")!=projectId}).sortedByDescending{it.optDouble("rawCreated",0.0)}
    }
  }
  suspend fun hydrateFaceScan(rawArtifactId:String,scan:JSONObject) {
    val array=scan.optJSONArray("people")?:JSONArray()
    val decoded=withContext(Dispatchers.IO) {
      (0 until array.length()).mapNotNull { index ->
        val person=array.optJSONObject(index)?:return@mapNotNull null
        val encoded=person.optString("cropBase64")
        val bitmap=runCatching { Base64.decode(encoded,Base64.DEFAULT).let { android.graphics.BitmapFactory.decodeByteArray(it,0,it.size) } }.getOrNull() ?: return@mapNotNull null
        FaceCandidate(person.optString("candidateId"),person.optInt("slotId",index),person.optInt("frameNumber",0),person.optDouble("timestampSeconds",0.0),person.optDouble("confidence",0.0),bitmap)
      }
    }
    faceScansByArtifact[rawArtifactId]=scan
    faceCandidatesByArtifact[rawArtifactId]=decoded
    if(decoded.size==1) selectedFaceTrackByArtifact[rawArtifactId]=decoded.first().slotId
  }
  suspend fun awaitBackgroundJob(targetProjectId:String,jobId:String,onProgress:(JSONObject)->Unit={}):JSONObject {
    requestNotificationPermissionForWork()
    val operation=BackgroundOperationStore.newMonitor(context,endpoint,targetProjectId,jobId)
    if(operation.optString("state") !in listOf("complete","failed","blocked","canceled","interrupted"))
      BackgroundSyncService.startMonitor(context,operation.optString("id"))
    while(true) {
      val saved=BackgroundOperationStore.get(context,operation.optString("id")) ?: error("The saved PC job could not be recovered.")
      val job=runCatching{JSONObject(saved.optString("currentJobJson"))}.getOrNull()?:JSONObject()
      if(job.length()>0) onProgress(job)
      when(saved.optString("state")) {
        "complete" -> return job
        "failed","blocked","canceled","interrupted" -> error(saved.optString("message").ifBlank{job.optString("error", "The PC job did not complete.")})
        "deferred" -> if(appInForeground) {
          BackgroundOperationStore.update(context,operation.optString("id")){put("state","queued")}
          BackgroundSyncService.startMonitor(context,operation.optString("id"))
        }
      }
      delay(750)
    }
  }
  suspend fun scanFaceArtifact(targetProjectId:String,rawArtifactId:String,rawSha256:String):JSONObject {
    if(!durableFacePipeline) error("The PC companion needs an update before detecting faces with this app version.")
    if(rawArtifactId.isBlank() || rawSha256.isBlank()) error("This older result needs to be refreshed before face detection.")
    val pendingKey="pendingFaceScan:$targetProjectId:$rawArtifactId:$rawSha256"
    val intentKey=prefs.getString(pendingKey,null)?:UUID.randomUUID().toString().also { prefs.edit().putString(pendingKey,it).apply() }
    val queued=api("POST","/api/v1/projects/$targetProjectId/face-target-jobs?rawArtifactId=$rawArtifactId&rawSha256=$rawSha256",extra=mapOf("Idempotency-Key" to intentKey))
    prefs.edit().remove(pendingKey).apply()
    val jobId=queued.getString("jobId")
    resultMessages[rawArtifactId]="Face detection queued · ${jobId.take(8)}"
    val job=awaitBackgroundJob(targetProjectId,jobId) { update -> resultMessages[rawArtifactId]="Face detection · ${update.optString("message").ifBlank { update.optString("status") }}" }
    val scanId=runCatching { JSONObject(job.optString("settings","{}")) }.getOrNull()?.optString("_faceScanId").orEmpty()
    if(scanId.isBlank()) error("Face detection finished without a saved scan. Detect faces again.")
    val response=api("GET","/api/v1/projects/$targetProjectId/face-scans/$scanId")
    hydrateFaceScan(rawArtifactId,response)
    return response
  }
  suspend fun loadFaceArtifactScan(targetProjectId:String,rawArtifactId:String,scanId:String):JSONObject {
    val response=withContext(Dispatchers.IO){api("GET","/api/v1/projects/$targetProjectId/face-scans/$scanId")}
    hydrateFaceScan(rawArtifactId,response)
    return response
  }
  suspend fun applyFaceToArtifact(targetProjectId:String,rawArtifactId:String,rawSha256:String,scanId:String,targetSlot:Int,model:String?,sourceFace:Boolean,upscale:Boolean=true,inputArtifactId:String?=null,candidateId:String?=null) {
    if(!durableFacePipeline) error("The PC companion needs an update before finishing videos with this app version.")
    val params="?rawArtifactId=$rawArtifactId&rawSha256=$rawSha256&scanId=$scanId&targetSlot=$targetSlot&sourceFace=$sourceFace&upscale=$upscale"+
      (model?.let { "&faceModel=${StudioApi.encodePath(it)}" }?:"")+(inputArtifactId?.let { "&inputArtifactId=${StudioApi.encodePath(it)}" }?:"")+(candidateId?.let { "&candidateId=${StudioApi.encodePath(it)}" }?:"")
    val intent="$targetProjectId|$rawArtifactId|$rawSha256|$scanId|$targetSlot|${model.orEmpty()}|$sourceFace|$upscale|${inputArtifactId.orEmpty()}|${candidateId.orEmpty()}"
    val pendingKeyName="pendingFaceFinish:"+MessageDigest.getInstance("SHA-256").digest(intent.toByteArray()).joinToString(""){"%02x".format(it)}
    val key=prefs.getString(pendingKeyName,null)?:UUID.randomUUID().toString().also { prefs.edit().putString(pendingKeyName,it).apply() }
    val queued=withContext(Dispatchers.IO){api("POST","/api/v1/projects/$targetProjectId/finish$params",extra=mapOf("Idempotency-Key" to key))}
    // Retain the key through transport failures, but allow a fresh user retry
    // after the server acknowledges enqueue and the worker later fails.
    prefs.edit().remove(pendingKeyName).apply()
    val jobId=queued.optString("jobId")
    resultMessages[rawArtifactId]="Finishing queued · ${jobId.take(8)}. You can leave this screen; the PC job will keep syncing."
    awaitBackgroundJob(targetProjectId,jobId) { update -> resultMessages[rawArtifactId]="${update.optString("stage", "Finishing video")} · ${update.optString("message", update.optString("status"))}" }
    resultMessages[rawArtifactId]="Finishing complete. Refresh Results to inspect the new version."
  }
  fun persistReferenceCorrectionDraft() {
    preparedReferenceCorrectionsDirty=true
    approvedReferenceSha="";referenceChoice="";referenceRouteDirty=true
    val array=JSONArray().also { points->preparedReferencePoints.forEach { point->points.put(JSONObject().put("x",point.x).put("y",point.y).put("label",if(point.include)1 else 0)) } }
    prefs.edit().putString("referenceCorrections:$projectId:$preparedReferenceId",array.toString())
      .putBoolean("referenceCorrectionsDirty:$projectId:$preparedReferenceId",true).apply()
  }
  suspend fun queuePreparedReference(route:String,allowStalePhotoRecovery:Boolean=true) {
    val projectSnapshot=projectId
    val previousArtifactId=preparedReferenceId
    referenceRouteDirty=true;showQwen=route=="guide";approvedReferenceSha="";referenceChoice=""
    val sourceSha=if(route=="guide") guideSha256 else originalReferenceSha256
    if(sourceSha.isBlank()) error(if(route=="guide") "Generate and review the current Qwen guide first." else "Upload the original reference photo first.")
    val correctionJson=JSONArray()
    val applicableCorrections=if(preparedReferenceRoute==route && preparedReferenceStatus=="ready") preparedReferencePoints.toList() else emptyList()
    applicableCorrections.forEach { correctionJson.put(JSONObject().put("frame",0).put("x",it.x).put("y",it.y).put("label",if(it.include)1 else 0)) }
    val body=JSONObject().put("route",route).put("mediaRevision",currentMediaRevision).put("sourceSha256",sourceSha)
      .put("fitMode",if(referenceFit.startsWith("Fill"))"cover" else "preserve")
      .put("width",if(resolution.startsWith("640"))640 else 832).put("height",if(resolution.startsWith("640"))384 else 480)
      .put("seed",if(route=="guide")lastQwenSeed else JSONObject.NULL).put("corrections",correctionJson)
    val encoded=body.toString()
    val fingerprint=MessageDigest.getInstance("SHA-256").digest(encoded.toByteArray()).joinToString(""){"%02x".format(it)}
    val same=prefs.getString("pendingReferenceFingerprint","")==fingerprint && prefs.getString("pendingReferenceProjectId","")==projectId
    val key=if(same) prefs.getString("pendingReferenceKey",null)?:UUID.randomUUID().toString() else UUID.randomUUID().toString()
    prefs.edit().putString("pendingReferenceFingerprint",fingerprint).putString("pendingReferenceKey",key)
      .putString("pendingReferenceProjectId",projectId).putString("pendingReferenceBody",encoded).apply()
    val response=withContext(Dispatchers.IO){api("POST","/api/v1/projects/$projectId/prepared-references",body,mapOf("Idempotency-Key" to key))}
    preparedReferenceId=response.getString("artifactId");preparedReferenceRoute=route;preparedReferenceStatus="queued"
    preparedReferenceError=""
    val oldCorrectionKey="referenceCorrections:$projectId:$previousArtifactId"
    val oldCorrectionDirtyKey="referenceCorrectionsDirty:$projectId:$previousArtifactId"
    preparedReferenceBitmap=null;preparedReferenceMaskBitmap=null;preparedReferenceSourceBitmap=null;preparedReferenceEditableMaskBitmap=null
    preparedReferencePoints.clear();preparedReferenceCorrectionsDirty=false
    prefs.edit().remove(oldCorrectionKey).remove(oldCorrectionDirtyKey).apply()
    preparedReferenceEditorMode=true;showPreparedMask=false;approvedReferenceSha="";referenceChoice=""
    prefs.edit().putString("activeJobId",response.getString("jobId")).putString("activeJobProjectId",projectId)
      .remove("pendingReferenceFingerprint").remove("pendingReferenceKey").remove("pendingReferenceProjectId").remove("pendingReferenceBody").apply()
    status="Preparing the exact reference image and mask · review required"
    try {
      pollJob(response.getString("jobId"))
    } catch(failure:Exception) {
      val staleQueuedPhoto=failure.message.orEmpty().contains("selected appearance reference changed while preparation was queued",ignoreCase=true)
      if(!staleQueuedPhoto || !allowStalePhotoRecovery) throw failure
      // The worker correctly refuses to spend time segmenting an obsolete photo.
      // Refresh the project and retry exactly once only if its confirmed photo hash
      // differs from the one this request snapshotted.
      val latest=runCatching { withContext(Dispatchers.IO){api("GET","/api/v1/projects/$projectSnapshot")} }.getOrNull()
      if(latest==null || projectId!=projectSnapshot) throw failure
      loadChecklist(latest)
      val recoveryKey="staleReferenceRecovered:$projectSnapshot:${response.optString("artifactId")}".take(240)
      val shouldRecover=shouldAutoReprepareChangedOriginal(route,sourceSha,originalReferenceSha256,wizardStep,
        prefs.getBoolean(recoveryKey,false))
      if(!shouldRecover) throw failure
      prefs.edit().putBoolean(recoveryKey,true).apply()
      preparedReferencePoints.clear()
      preparedReferenceBitmap=null;preparedReferenceMaskBitmap=null
      preparedReferenceImageSha="";preparedReferenceMaskSha="";preparedReferenceSourceRevision=""
      approvedReferenceSha="";referenceChoice=""
      status="The photo changed while waiting. Preparing the newly selected photo now."
      queuePreparedReference(route,allowStalePhotoRecovery=false)
    }
  }
  suspend fun approvePreparedReference() {
    if(preparedReferenceBitmap==null || preparedReferenceMaskBitmap==null || preparedReferenceStatus!="ready") error("Wait for the prepared image and mask to load before approving.")
    if(preparedReferenceCorrectionsDirty) error("Rebuild the reference mask to apply your Include/Exclude corrections before approving.")
    val body=JSONObject().put("artifactId",preparedReferenceId).put("imageSha256",preparedReferenceImageSha)
      .put("maskSha256",preparedReferenceMaskSha).put("sourceRevision",preparedReferenceSourceRevision)
    val saved=withContext(Dispatchers.IO){api("POST","/api/v1/projects/$projectId/prepared-references/approve",body)}
    referenceRouteDirty=false
    loadChecklist(saved);referenceChoice=preparedReferenceRoute
    status="Approved exact ${preparedReferenceRoute} reference image and mask · ${preparedReferenceImageSha.take(12)}"
  }
  LaunchedEffect(preparedReferenceId,preparedReferenceStatus,preparedReferenceImageSha,preparedReferenceMaskSha,endpoint,token) {
    if(preparedReferenceId.isNotBlank() && preparedReferenceStatus=="ready" && token.isNotBlank()) {
      runCatching { loadPreparedReferenceAssets() }.onFailure { status="Prepared reference is ready, but its preview could not be loaded. Reconnect and retry the preview." }
    }
  }
  suspend fun submitMaskJob(route: String, keyPref: String) {
    val isTracking=route.endsWith("/track-mask")
    val jobProject=projectId;val videoSnapshot=currentVideoRevision
    if(jobProject.isBlank() || videoSnapshot.isBlank()) error("Wait for the current video to load before building its mask.")
    val selectedPreviewFrame=currentFrame
    val selectedStart=trimStartFrame;val selectedEnd=trimEndFrame
    val pointsSnapshot=taps.toList()
    val pointsSnapshotSignature=pointsSnapshot.joinToString("|") { "${it.frame}:${it.x}:${it.y}:${it.include}" }
    val intent=if(isTracking)"$jobProject:$videoSnapshot:$selectedStart:$selectedEnd:$pointsSnapshotSignature" else "$jobProject:$videoSnapshot:$route:$selectedPreviewFrame:$pointsSnapshotSignature"
    val intentPref="${keyPref}Intent"
    val existingKey=prefs.getString(keyPref,null).takeIf { prefs.getString(intentPref,"")==intent }
    val key = existingKey ?: UUID.randomUUID().toString().also {
      val points = JSONArray().also { array -> pointsSnapshot.forEach { array.put(it.json()) } }.toString()
      prefs.edit().putString(keyPref, it).putString("pendingMaskRoute", route)
        .putString(intentPref,intent).putString("pendingMaskProjectId", jobProject).putString("pendingMaskVideoRevision",videoSnapshot).putString("pendingMaskPoints", points)
        .putInt("pendingMaskStartFrame",selectedStart).putInt("pendingMaskEndFrame",selectedEnd).apply()
    }
    // Persist the exact point snapshot used to derive the idempotency key before
    // asking the companion to create a tracking job. This prevents a later
    // editor refresh or delayed save from changing the submitted corrections.
    maskPointsSaveState="Saving ${pointsSnapshot.size} correction points…"
    savePoints(pointsSnapshot,jobProject,videoSnapshot)
    if(projectId!=jobProject || currentVideoRevision!=videoSnapshot) error("The video changed while saving the points. Return to the current video and review its selection.")
    if(selectionSignature==pointsSnapshotSignature) {
      localMaskPointsDirty=false
      maskPointsSaveState="${pointsSnapshot.size} correction points saved"
    }
    val body=if(isTracking)JSONObject().put("startFrame",selectedStart).put("endFrame",selectedEnd) else null
    val response = withContext(Dispatchers.IO) { api("POST", route, body, extra = mapOf("Idempotency-Key" to key,"X-Scail-Video-Revision" to videoSnapshot)) }
    val id = response.getString("jobId")
    prefs.edit().putString("activeJobId", id).putString("activeJobProjectId", projectId)
      .also { if(!isTracking) it.putInt("maskPreviewFrame:$id",selectedPreviewFrame) }
      .remove(keyPref).remove(intentPref).remove("pendingMaskRoute").remove("pendingMaskProjectId").remove("pendingMaskVideoRevision").remove("pendingMaskPoints")
      .remove("pendingMaskStartFrame").remove("pendingMaskEndFrame").apply()
    pollJob(id)
  }

  // A job poll can time out while Android is backgrounded. The foreground
  // reconnect may see busy=true and skip reattaching to the persisted job;
  // rerun recovery when that request settles so terminal state is reconciled.
  LaunchedEffect(endpoint, token, connectionRefresh, appInForeground, busy) {
    if (appInForeground && endpoint.isNotBlank() && token.isNotBlank()) {
      var retryDelayMs = 2000L
      var consecutiveTransportFailures = 0
      while (true) {
       var healthPassed = false
       try {
        val info = withContext(Dispatchers.IO) { api("GET", "/health") }
        if (!info.optBoolean("ok")) error("The PC companion health check did not report ready.")
        healthPassed = true
        consecutiveTransportFailures = 0
        serverState = if (info.optBoolean("ok")) "PC connected" else "PC unavailable"
        prefs.edit().putString("backgroundConnectionState",if(info.optBoolean("ok"))"connected" else "reconnecting").putLong("backgroundConnectionCheckedAt",System.currentTimeMillis()).apply()
        if(info.optBoolean("ok") && !prefs.getBoolean("backgroundConnectionEnabled",false) && !prefs.getBoolean("backgroundConnectionManuallyStopped",false)) BackgroundSyncService.startConnectionWatch(context)
        if (info.optBoolean("ok") && status == "Connect to your PC companion to begin") {
          status = if (projectId.isBlank()) "PC connected · choose a reference image and driving video."
            else if(serverMaskReady) "Person mask ready. Review your reference and render." else "Video loaded. Build the person mask, then review and render."
        }
        val caps = withContext(Dispatchers.IO) { api("GET", "/api/v1/capabilities") }
        qwenRotationSupported=caps.optBoolean("qwenFrameRotation",false)
        trimSupported=caps.optBoolean("trimSupported",false)
        resumableUploadsSupported=caps.optBoolean("resumableUploads",false)
        encryptedPhoneUploads=caps.optString("encryptedPhoneUploads")=="dpapi-aesgcm-v1"
        val faces = caps.optJSONArray("faceModels") ?: JSONArray()
        faceModels = (0 until faces.length()).map { faces.getJSONObject(it).optString("name") }
        faceForgeReady=caps.optBoolean("faceForgeReady",false)
        faceForgeState=caps.optString("faceForgeState",if(faceForgeReady)"ready" else "offline")
        durableFacePipeline=caps.optBoolean("durableFacePipeline",false)
        renderStandbySupported=caps.optBoolean("renderStandbyQueue",false)
        clipCatalogSupported=caps.optBoolean("clipCatalog",false)
        val installedRanks=caps.optJSONArray("loras")?:JSONArray()
        loraOptions=listOf("None")+(0 until installedRanks.length()).mapNotNull { when(installedRanks.optString(it)){"rank128"->"LightX2V rank-128 · experimental";"rank64"->"LightX2V rank-64 · experimental";else->null} }
        val jobList=withContext(Dispatchers.IO) { JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/jobs").decodeToString()) }
        jobs=(0 until jobList.length()).map { jobList.getJSONObject(it) }
        val projectList=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/projects").decodeToString())}
        val restoredProjectId=projectId
        if(restoredProjectId.isNotBlank() && (0 until projectList.length()).none{projectList.optJSONObject(it)?.optString("id")==restoredProjectId}) {
          recoverMissingCompanionProject(restoredProjectId)
        }
        results=(0 until projectList.length()).flatMap{index->val p=projectList.getJSONObject(index);resultItems(p).map{card->if(p.optString("stage")=="visual_rejected")card.put("name","VISUAL REVIEW REJECTED · "+card.optString("name"));card}}.sortedByDescending{it.optDouble("rawCreated",0.0)}
        val hasPendingMedia=prefs.getBoolean("pendingReferenceUpload",false)||prefs.getBoolean("pendingVideoUpload",false)
        if(prefs.getBoolean("mediaSelectionPending",false)!=hasPendingMedia) prefs.edit().putBoolean("mediaSelectionPending",hasPendingMedia).apply()
        if(projectId.isNotBlank()) {
          val restoringProject=projectId
          val saved=withContext(Dispatchers.IO){api("GET","/api/v1/projects/$restoringProject")}
          val hasVideo=saved.optString("video_path").isNotBlank() && saved.optString("video_path")!="null"
          val hasReference=saved.optString("reference_path").isNotBlank() && saved.optString("reference_path")!="null"
          if(projectId==restoringProject) {
            loadChecklist(saved)
            if(hasVideo) {
              totalFrames=saved.optInt("frames",1).coerceAtLeast(1);mediaFps=saved.optDouble("fps",23.976).toFloat();trimStartFrame=if(trimSupported)prefs.getInt("trimStartFrame",0).coerceIn(0,totalFrames-1) else 0;trimEndFrame=if(trimSupported)prefs.getInt("trimEndFrame",totalFrames-1).coerceIn(trimStartFrame,totalFrames-1) else totalFrames-1;currentFrame=currentFrame.coerceIn(0,totalFrames-1)
            }
            mediaReady=hasVideo && hasReference
          }
          if(projectId==restoringProject && !pendingReferenceUpload && hasReference) {
            val referenceRevision=currentMediaRevision
            val sha=saved.optString("reference_sha256","")
            if((referenceBitmap==null || referenceBitmapSha!=sha) && sha.isNotBlank()) {
              val photo=cachedProjectAsset(restoringProject,uploadedReferenceCacheKey(sha),"/api/v1/projects/$restoringProject/result/reference?sha256=$sha")
              val decoded=decodeStudioImage(photo)
              if(projectId==restoringProject && currentMediaRevision==referenceRevision && !pendingReferenceUpload && originalReferenceSha256==sha) {
                referenceBitmap=decoded;referenceBitmapSha=sha;referencePreviewUnavailable=decoded==null
              }
            }
          }
          if(projectId==restoringProject && !pendingVideoUpload && saved.optString("video_path").isNotBlank() && saved.optString("video_path")!="null") {
            val restoringRevision=currentMediaRevision
            if(projectId==restoringProject && currentMediaRevision==restoringRevision && !pendingVideoUpload && shouldRestoreRemoteMaskPoints(localMaskPointsDirty)) {
              val savedPoints=saved.optJSONArray("mask_points")?:JSONArray()
              taps.clear()
              for(i in 0 until savedPoints.length()) { val point=savedPoints.getJSONObject(i); taps.add(TapPoint(point.optInt("frame"),point.optDouble("x").toFloat(),point.optDouble("y").toFloat(),point.optInt("label",1)==1)) }
              serverMaskReady=saved.optBoolean("mask_ready",false)
              trackedSelection=if(serverMaskReady) taps.joinToString("|") { "${it.frame}:${it.x}:${it.y}:${it.include}" } else ""
            }
            val restoringFrame=currentFrame
            val restoringVideoRevision=saved.optString("video_revision","")
            val bytes=cachedProjectAsset(restoringProject,videoFrameCacheKey(restoringVideoRevision,restoringFrame),"/api/v1/projects/$restoringProject/frame/$restoringFrame")
            val decodedFrame=decodeStudioImage(bytes)
            if(projectId==restoringProject && currentMediaRevision==restoringRevision && currentVideoRevision==restoringVideoRevision && currentFrame==restoringFrame && !pendingVideoUpload) { frameBitmap=decodedFrame;frameBitmapVideoRevision=restoringVideoRevision;videoPreviewUnavailable=decodedFrame==null }
            if(projectId==restoringProject && currentMediaRevision==restoringRevision && !pendingReferenceUpload && saved.optString("guide_path").isNotBlank() && saved.optString("guide_path")!="null" && saved.optString("guide_media_revision")==restoringRevision) {
              val expectedGuide=guideSha256
              val guide=cachedProjectAsset(restoringProject,"guide:$expectedGuide","/api/v1/projects/$restoringProject/result/guide?sha256=$expectedGuide")
              val decodedGuide=decodeStudioImage(guide)
              if(projectId==restoringProject && currentMediaRevision==restoringRevision && guideSha256==expectedGuide && !pendingReferenceUpload) guideBitmap=decodedGuide
            } else if(projectId==restoringProject && currentMediaRevision==restoringRevision && !pendingReferenceUpload) guideBitmap=null
          }
        }
        val pendingRoute = prefs.getString("pendingMaskRoute", "") ?: ""
        val pendingProject = prefs.getString("pendingMaskProjectId", "") ?: ""
        if (pendingRoute.isNotBlank() && pendingProject.isNotBlank()) {
          val keyPref = if (pendingRoute.contains("mask-preview")) "pendingMaskPreviewKey" else "pendingTrackMaskKey"
          val key = prefs.getString(keyPref, "") ?: ""
          if (key.isNotBlank() && (projectId.isBlank() || projectId==pendingProject)) {
            val pendingRevision=prefs.getString("pendingMaskVideoRevision", "").orEmpty()
            val pendingCurrent=withContext(Dispatchers.IO) { api("GET","/api/v1/projects/$pendingProject") }
            if(pendingRevision.isBlank() || pendingCurrent.optString("video_revision","")!=pendingRevision) {
              prefs.edit().remove(keyPref).remove("${keyPref}Intent").remove("pendingMaskRoute").remove("pendingMaskProjectId").remove("pendingMaskVideoRevision").remove("pendingMaskPoints").remove("pendingMaskStartFrame").remove("pendingMaskEndFrame").apply()
              status="An older mask request was discarded because its video changed. Review the current video and its points."
            } else {
            projectId = pendingProject
            val pendingStart=prefs.getInt("pendingMaskStartFrame",trimStartFrame)
            val pendingEnd=prefs.getInt("pendingMaskEndFrame",trimEndFrame)
            val savedPoints = prefs.getString("pendingMaskPoints", "[]") ?: "[]"
            withContext(Dispatchers.IO) {
              StudioApi.request(endpoint, token, "POST", "/api/v1/projects/$pendingProject/mask-points", savedPoints.toByteArray(),extra=mapOf("X-Scail-Video-Revision" to pendingRevision))
            }
            val pendingBody=if(pendingRoute.endsWith("/track-mask"))JSONObject().put("startFrame",pendingStart).put("endFrame",pendingEnd) else null
            val response = withContext(Dispatchers.IO) { api("POST", pendingRoute, pendingBody, extra = mapOf("Idempotency-Key" to key,"X-Scail-Video-Revision" to pendingRevision)) }
            val recoveredId = response.getString("jobId")
            prefs.edit().putString("activeJobId", recoveredId).putString("activeJobProjectId", pendingProject)
              .remove(keyPref).remove("${keyPref}Intent").remove("pendingMaskRoute").remove("pendingMaskProjectId").remove("pendingMaskVideoRevision").remove("pendingMaskPoints")
              .remove("pendingMaskStartFrame").remove("pendingMaskEndFrame").apply()
            }
          }
        }
        val pendingRenderKey=prefs.getString("pendingRenderKey","")?:""
        val pendingReferenceKey=prefs.getString("pendingReferenceKey","")?:""
        val pendingReferenceProject=prefs.getString("pendingReferenceProjectId","")?:""
        val pendingReferenceBody=prefs.getString("pendingReferenceBody","")?:""
        if(pendingReferenceKey.isNotBlank() && pendingReferenceProject.isNotBlank() && pendingReferenceBody.isNotBlank()) {
          projectId=pendingReferenceProject
          val body=JSONObject(pendingReferenceBody)
          val response=withContext(Dispatchers.IO){api("POST","/api/v1/projects/$pendingReferenceProject/prepared-references",body,mapOf("Idempotency-Key" to pendingReferenceKey))}
          preparedReferenceId=response.getString("artifactId");preparedReferenceRoute=body.optString("route");preparedReferenceStatus="queued"
          prefs.edit().putString("activeJobId",response.getString("jobId")).putString("activeJobProjectId",pendingReferenceProject)
            .remove("pendingReferenceFingerprint").remove("pendingReferenceKey").remove("pendingReferenceProjectId").remove("pendingReferenceBody").apply()
          pollJob(response.getString("jobId"))
        }
        val pendingRenderProject=prefs.getString("pendingRenderProjectId","")?:""
        val pendingRenderBody=prefs.getString("pendingRenderBody","")?:""
        if(pendingRenderKey.isNotBlank() && pendingRenderProject.isNotBlank() && pendingRenderBody.isNotBlank()) {
          projectId=pendingRenderProject
          val response=withContext(Dispatchers.IO){api("POST","/api/v1/projects/$pendingRenderProject/render",JSONObject(pendingRenderBody),mapOf("Idempotency-Key" to pendingRenderKey))}
          val recoveredRenderId=response.getString("jobId")
          prefs.edit().putString("activeJobId",recoveredRenderId).putString("activeJobProjectId",pendingRenderProject).remove("pendingRenderFingerprint").remove("pendingRenderKey").remove("pendingRenderProjectId").remove("pendingRenderBody").apply()
        }
        val pendingJobId = prefs.getString("activeJobId", "") ?: ""
        if (pendingJobId.isNotBlank() && !busy) {
          val savedJob = withContext(Dispatchers.IO) { api("GET", "/api/v1/jobs/$pendingJobId") }.getJSONObject("job")
          projectId = prefs.getString("activeJobProjectId", projectId) ?: projectId
          activeJob = pendingJobId
          status = if (savedJob.optString("status") in listOf("queued", "running"))
            "Reconnected · PC job continues while the phone is locked"
          else "Reconnected · syncing the finished PC job and its results"
          // Reconcile terminal jobs through the same finalization path as live polling.
          // Clearing only the preference left the stale progress chip/dialog visible and
          // failed to reload completed masks after a phone/Tailscale disconnect.
          submitWork { pollJob(pendingJobId) }
        }
        if(status.startsWith("Connection interrupted") || status.startsWith("Tailscale name did not resolve")) status=if(mediaReady) "Video loaded. Continue with the person mask below." else "Connected. Choose your reference and video."
        if (status.startsWith("Phone DNS could not resolve")) {
          status = "PC reconnected. Tap Upload media again if the interrupted upload needs resuming."
        }
        // This effect also refreshes capabilities, jobs and project state. Without
        // a success delay it continuously hammered the companion and could make
        // ordinary sync errors look like a lost PC connection.
        retryDelayMs = 2000L
        delay(5000L)
       } catch (e: CancellationException) {
        throw e
       } catch (e: Exception) {
        val isDnsFailure = generateSequence<Throwable>(e) { it.cause }.any { it is UnknownHostException }
        val isAuthFailure = e.message?.contains("HTTP 401") == true
        val isTransportFailure = generateSequence<Throwable>(e) { it.cause }.any { it is java.io.IOException }
        val linkFailure = !healthPassed || isDnsFailure || isTransportFailure
        if (linkFailure) {
          consecutiveTransportFailures++
          val showReconnect = isAuthFailure || consecutiveTransportFailures >= 2 || serverState !in listOf("PC connected", "Reconnecting…", "Waiting for Tailscale")
          if (showReconnect) {
            serverState = when { isAuthFailure -> "Check pairing"; isDnsFailure -> "Waiting for Tailscale"; else -> "Reconnecting…" }
            prefs.edit().putString("backgroundConnectionState","reconnecting").putLong("backgroundConnectionCheckedAt",System.currentTimeMillis()).putString("backgroundConnectionError",e.message.orEmpty().take(180)).apply()
          }
          status = when {
            isAuthFailure -> "Pairing was rejected. Check the saved token in Connect settings."
            isDnsFailure -> "Tailscale name did not resolve; retrying automatically. Check that Tailscale is connected on this phone."
            else -> "Connection interrupted (${e.message ?: e.javaClass.simpleName}); retrying automatically."
          }
        } else {
          // Health succeeded, so keep the connection indicator steady when a
          // separate capability/project refresh fails. Keep the action error
          // visible without falsely claiming the companion disconnected.
          serverState = "PC connected"
          prefs.edit().putString("backgroundConnectionState","connected").putLong("backgroundConnectionCheckedAt",System.currentTimeMillis()).remove("backgroundConnectionError").apply()
          status = "PC connected · Sync refresh failed: ${e.message ?: e.javaClass.simpleName}"
        }
        if (isAuthFailure && !healthPassed) return@LaunchedEffect
        delay(retryDelayMs)
        retryDelayMs = (retryDelayMs * 2).coerceAtMost(30000L)
       }
      }
    }
  }

  // Keep Jobs and Results truthful when another client completes work or the
  // phone reconnects after being backgrounded. The companion remains authoritative.
  LaunchedEffect(tab, endpoint, token, appInForeground) {
    if (appInForeground && tab in listOf(1, 2, 3, 4) && endpoint.isNotBlank() && token.isNotBlank()) {
      while (true) {
        try {
          if (tab == 1) {
            val rows = withContext(Dispatchers.IO) {
              JSONArray(StudioApi.request(endpoint, token, "GET", "/api/v1/jobs").decodeToString())
            }
            jobs = (0 until rows.length()).map { rows.getJSONObject(it) }
          } else if(tab==2) {
            val rows=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/render-standby").decodeToString())}
            standbyRenders=(0 until rows.length()).map{rows.getJSONObject(it)}
            val jobRows=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/jobs").decodeToString())}
            jobs=(0 until jobRows.length()).map{jobRows.getJSONObject(it)}
          } else if(tab==4) {
            val rows = withContext(Dispatchers.IO) {
              JSONArray(StudioApi.request(endpoint, token, "GET", "/api/v1/projects").decodeToString())
            }
            val jobRows=withContext(Dispatchers.IO) { JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/jobs").decodeToString()) }
            jobs=(0 until jobRows.length()).map { jobRows.getJSONObject(it) }
            // Keep every immutable render/version artifact when polling. Flattening projects
            // to mutable current paths made older result cards lose their identity on refresh.
            results = (0 until rows.length()).flatMap { index -> resultItems(rows.getJSONObject(index)) }.sortedByDescending { it.optDouble("rawCreated",0.0) }
          } else {
            val route=if(catalogFavoritesOnly)"/api/v1/clip-catalog?favoritesOnly=true" else "/api/v1/clip-catalog"
            val rows=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET",route).decodeToString())}
            clipCatalogItems=(0 until rows.length()).map{rows.getJSONObject(it)};catalogLoaded=true;catalogError=""
          }
        } catch (e: Exception) {
          // A temporary disconnect should not erase the last known server state.
          if(tab==4 && !catalogLoaded) catalogError=e.message ?: "Could not load the clip catalog."
        }
        delay(5000)
      }
    }
  }

  LaunchedEffect(projectId,currentMediaRevision,currentVideoRevision,currentFrame,mediaReady,endpoint,token,appInForeground,connectionRefresh,selectionSignature,serverMaskReady,maskReady,maskOverlayReload) {
    if (appInForeground && projectId.isNotBlank() && mediaReady && endpoint.isNotBlank() && token.isNotBlank()) {
      val requestedProject=projectId;val requestedRevision=currentMediaRevision;val requestedVideoRevision=currentVideoRevision;val requestedFrame=currentFrame
      delay(350)
      try {
        val bytes=withContext(Dispatchers.IO){StudioApi.request(endpoint,token,"GET","/api/v1/projects/$requestedProject/frame/$requestedFrame")}
        val bitmap=decodeStudioImage(bytes)
        if(bitmap!=null && projectId==requestedProject && currentMediaRevision==requestedRevision && currentVideoRevision==requestedVideoRevision && currentFrame==requestedFrame) { frameBitmap=bitmap;frameBitmapVideoRevision=requestedVideoRevision }
      } catch (_: Exception) { }
      val previewNeeded=!maskReady && taps.any { it.frame==requestedFrame && it.include }
      if(maskReady || previewNeeded) try {
        val bytes=if(maskReady) withContext(Dispatchers.IO){StudioApi.request(endpoint,token,"GET","/api/v1/projects/$requestedProject/mask-frame/$requestedFrame")}
          else cachedProjectAsset(requestedProject,"mask-preview-v2:$requestedVideoRevision:$requestedFrame:$selectionSignature","/api/v1/projects/$requestedProject/mask-preview-frame/$requestedFrame")
        val bitmap=decodeStudioImage(bytes)
        if(projectId==requestedProject && currentMediaRevision==requestedRevision && currentVideoRevision==requestedVideoRevision && currentFrame==requestedFrame) {
          maskBitmap=bitmap
          maskOverlayError=if(bitmap==null) "The PC returned an unreadable mask overlay. Reload it before sending the mask." else ""
        }
      } catch (e: Exception) {
        if(projectId==requestedProject && currentMediaRevision==requestedRevision && currentVideoRevision==requestedVideoRevision && currentFrame==requestedFrame) {
          maskBitmap=null
          maskOverlayError=if(maskReady) "Tracking completed, but this frame's mask overlay could not load: ${e.message?.take(220) ?: "PC request failed"}" else "Mask preview could not load: ${e.message?.take(220) ?: "PC request failed"}"
        }
      }
      else if(projectId==requestedProject && currentMediaRevision==requestedRevision && currentVideoRevision==requestedVideoRevision && currentFrame==requestedFrame) maskBitmap=null
    }
  }

  LaunchedEffect(checklistKeyLoaded,clipChoice,faceDecision,faceChoice,faceTargetMode,finishingChoice,approvedMaskSha,maskAttachmentSha,maskAttachmentVideoRevision,maskAttachmentMaskSha,maskAttachmentStartFrame,maskAttachmentEndFrame,showQwen,referenceRouteDirty) {
    if(checklistKeyLoaded.isNotBlank() && currentMediaRevision.isNotBlank()) {
      val saved=JSONObject().put("clip",clipChoice).put("face",faceDecision).put("faceModel",faceChoice).put("faceTargetMode",faceTargetMode).put("finish",finishingChoice).put("mask",approvedMaskSha).put("maskAttachment",maskAttachmentSha).put("maskAttachmentVideoRevision",maskAttachmentVideoRevision).put("maskAttachmentMaskSha",maskAttachmentMaskSha).put("maskAttachmentStartFrame",maskAttachmentStartFrame).put("maskAttachmentEndFrame",maskAttachmentEndFrame).put("qwenRequested",showQwen).put("referenceRouteDirty",referenceRouteDirty)
      prefs.edit().putString(checklistKeyLoaded,saved.toString()).apply()
      prefs.edit().putString("faceChoice",faceChoice).apply()
    }
  }
  LaunchedEffect(wizardStep) { prefs.edit().putInt("wizardStep",wizardStep).apply();createListState.scrollToItem(0) }
  LaunchedEffect(checklistKeyLoaded,completedSteps) {
    if(!wizardRestored && checklistKeyLoaded.isNotBlank() && checklist.mediaLoaded) {
      wizardStep=(1..6).firstOrNull { step -> when(step){1->!checklist.mediaLoaded;2->clipChoice.isBlank();3->!maskConfirmed||maskAttachmentSha.isBlank();4->referenceChoice.isBlank()||approvedReferenceSha.isBlank();5->faceDecision.isBlank()||finishingChoice.isBlank();else->true} } ?: 6
      wizardRestored=true
    }
  }
  val currentJobInfo=activeJobInfo
  val currentJobKind=currentJobInfo?.optString("kind","")?:""
  val currentJobStage=readableJobStage(currentJobInfo?.optString("stage","")?:"")
  val currentJobMessage=withoutEmbeddedEta(currentJobInfo?.optString("message","")?:status)
  val currentJobProgress=currentJobInfo?.optDouble("progress",progress.toDouble())?.toFloat()?.coerceIn(0f,1f)?:progress.coerceIn(0f,1f)
  val currentFrameProgress=parseMeasuredProgress(currentJobMessage)
  val compactJobTitle=when(currentJobKind){"track"->"Mask tracking";"mask_preview"->"Mask preview";"qwen"->"Qwen guide";"render"->"Rendering";"finish"->"Finishing video";else->"Starting mask"}
  val compactJobSubtitle=currentFrameProgress?.let{"${it.action} ${it.current}/${it.total}"}?:currentJobStage.ifBlank{"Connecting to PC"}
  val showCompactJob=activeJob.isNotBlank() || (busy && tab==0 && wizardStep==3)
  val progressStartedAt=activeJobStartedAtMs.takeIf{activeJob.isNotBlank()}?:busyStartedAtMs
  val progressElapsedSeconds=if(progressStartedAt>0)((progressClockMs-progressStartedAt)/1000.0).coerceAtLeast(0.0) else 0.0
  val progressUpdateAgeSeconds=if(activeJobLastUpdateAtMs>0)((progressClockMs-activeJobLastUpdateAtMs)/1000.0).coerceAtLeast(0.0) else 0.0
  Scaffold(
    topBar = { Column {
      CenterAlignedTopAppBar(title={ Column(horizontalAlignment=Alignment.CenterHorizontally){ Text("SCAIL Studio",fontWeight=FontWeight.Bold); Text(serverState,fontSize=12.sp,color=MaterialTheme.colorScheme.primary) } }, actions={ TextButton(onClick={showConnection=true}){Text("Connect")} })
      if(actionError.isNotBlank()) Column(Modifier.fillMaxWidth().padding(horizontal=16.dp,vertical=4.dp)) {
        Row(verticalAlignment=Alignment.CenterVertically) {
          Text(actionError,Modifier.weight(1f),color=MaterialTheme.colorScheme.error,style=MaterialTheme.typography.bodySmall)
          TextButton(onClick={recoveryDialog=actionRecovery ?: recoveryGuideFor(actionError)}) { Text("How to fix") }
          TextButton(onClick={actionError="";actionRecovery=null}) { Text("Dismiss") }
        }
      }
      if(notificationsDenied) Row(
        Modifier.fillMaxWidth().padding(horizontal=16.dp,vertical=4.dp),
        verticalAlignment=Alignment.CenterVertically
      ) {
        Text("Notifications are off. PC jobs continue, but this phone cannot alert you while SCAIL is in the background.",
          Modifier.weight(1f), style=MaterialTheme.typography.bodySmall, color=MaterialTheme.colorScheme.onSurfaceVariant)
        TextButton(onClick={
          val settings=if(android.os.Build.VERSION.SDK_INT>=26)
            Intent(android.provider.Settings.ACTION_APP_NOTIFICATION_SETTINGS)
              .putExtra(android.provider.Settings.EXTRA_APP_PACKAGE,context.packageName)
          else Intent(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
            .setData(Uri.fromParts("package",context.packageName,null))
          context.startActivity(settings)
        }) { Text("Enable") }
      }
    } },
    floatingActionButton = { if(showCompactJob) CompactJobProgressChip(currentJobTitle=compactJobTitle,subtitle=compactJobSubtitle,progress=currentJobProgress,showReportedProgress=activeJobInfo!=null,onClick={showJobProgressDetails=true}) },
    bottomBar = { Column { if(tab==0) {
      if(wizardStep==1) {
        if(!canContinueMedia) Text(when {
          serverState!="PC connected" -> "Connect to the PC to save both files."
          pendingReferenceUpload || pendingVideoUpload -> "Wait for both uploads to be confirmed on the PC."
          else -> "Choose a reference photo and driving video."
        },Modifier.padding(horizontal=20.dp),style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
        Button(onClick={wizardStep=2},enabled=canContinueMedia,modifier=Modifier.fillMaxWidth().padding(horizontal=16.dp,vertical=8.dp)) {
          Text("Continue to clip")
        }
      } else {
        if(wizardStep<6 && !canAdvance && !busy) Text(nextReason,Modifier.padding(horizontal=20.dp),style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
        Row(Modifier.fillMaxWidth().padding(horizontal=16.dp,vertical=6.dp),horizontalArrangement=Arrangement.spacedBy(10.dp)){OutlinedButton(onClick={if(wizardStep>1)wizardStep--},enabled=wizardStep>1&&!busy,modifier=Modifier.weight(1f)){Text("Back")};if(wizardStep<6)Button(onClick={if(canAdvance)wizardStep++ else status="Complete this step before continuing"},enabled=canAdvance&&!busy,modifier=Modifier.weight(1f)){Text("Next")}}
      }
    };NavigationBar { listOf("Create","Jobs","Queue","Clips","Results").forEachIndexed { i,label -> NavigationBarItem(selected=tab==i,onClick={tab=i},icon={Text(listOf("＋","◷","⇢","▧","▣")[i])},label={Text(label)}) } } } }
  ) { padding ->
    when(tab) {
      0 -> LazyColumn(Modifier.fillMaxSize().padding(padding).padding(horizontal=16.dp),state=createListState,verticalArrangement=Arrangement.spacedBy(12.dp),contentPadding=PaddingValues(top=12.dp,bottom=24.dp)) {
        item { Text("Create your video", style=MaterialTheme.typography.headlineSmall, fontWeight=FontWeight.Bold)
          Text("Step $wizardStep of 6 · "+listOf("Your media","Clip length","Select the person","Appearance reference","Finishing","Review and render")[wizardStep-1],color=MaterialTheme.colorScheme.onSurfaceVariant)
          Row(verticalAlignment=Alignment.CenterVertically){Text("$completedSteps of 6 requirements complete",Modifier.weight(1f),style=MaterialTheme.typography.bodyMedium);Text("${(completedSteps*100/6)}%",color=MaterialTheme.colorScheme.primary,fontWeight=FontWeight.SemiBold)}
              LinearProgressIndicator(progress={completedSteps/6f},modifier=Modifier.fillMaxWidth())
        }
        if(wizardStep==1) {
          item {
            Card(Modifier.fillMaxWidth()) { Row(Modifier.padding(horizontal=16.dp,vertical=6.dp),verticalAlignment=Alignment.CenterVertically) {
              Column(Modifier.weight(1f)) { Text(projectName,style=MaterialTheme.typography.titleSmall,fontWeight=FontWeight.SemiBold);Text("Step 1 · Media",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant) }
              TextButton(onClick={resetSetupDecisions();projectId="";prefs.edit().remove("projectId").apply();mediaReady=false;currentFrame=0;totalFrames=1;trimStartFrame=0;trimEndFrame=0;taps.clear();frameBitmap=null;maskBitmap=null;guideBitmap=null;referenceChoice="";referenceUri=null;videoUri=null;referenceStagedPath="";videoStagedPath="";pendingReferenceUpload=false;pendingVideoUpload=false;referenceSavedOnPc=false;videoSavedOnPc=false;referenceBitmap=null;referenceBitmapSha="";referenceSavedName="";videoSavedName="";referenceSavedBytes=0L;videoSavedBytes=0L;setMediaUploadState("reference","empty");setMediaUploadState("video","empty");prefs.edit().remove("referenceUri").remove("videoUri").remove("selectedMediaPath:reference").remove("selectedMediaPath:video").remove("pendingUploadKey:reference").remove("pendingUploadKey:video").remove("trimStartFrame").remove("trimEndFrame").remove("mediaSelectionPending").remove("savedName:reference").remove("savedName:video").remove("savedBytes:reference").remove("savedBytes:video").putBoolean("pendingReferenceUpload",false).putBoolean("pendingVideoUpload",false).apply();status="New project draft"}){Text("New project")}
            } }
          }
          item { MediaUploadCard(title="Reference photo",role="reference",saved=referenceSavedOnPc,savedPreview=referenceBitmap,
            pendingPreview=pendingReferenceBitmap,savedName=referenceSavedName,pendingName=referenceSelectionName,savedBytes=referenceSavedBytes,
            pendingBytes=referenceSelectionBytes,state=referenceUploadState,pending=pendingReferenceUpload,replaceConfirmation=referenceReplaceConfirmation,
            transferBytes=referenceTransferredBytes,transferTotal=referenceTransferTotalBytes,previewUnavailable=referencePreviewUnavailable,
            onChoose={imagePicker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly))},
            onConfirmReplace={referenceReplaceConfirmation=false;prefs.edit().putBoolean("referenceReplaceConfirmation",false).apply();setMediaUploadState("reference","ready")},
            onKeepCurrent={clearPendingMediaSelection("reference",selectedMediaRevision("reference"))},onCancel={cancelMediaUpload("reference")},
            onRetry={val uri=referenceUri;val revision=selectedMediaRevision("reference");if(uri!=null && (referenceStagedPath.isBlank()||!File(referenceStagedPath).isFile))stagePickerSelection("reference",uri,revision) else setMediaUploadState("reference","ready")},
            onRetryPreview={ submitWork {
              val p=projectId
              val saved=withContext(Dispatchers.IO){api("GET","/api/v1/projects/$p")}
              val sha=saved.optString("reference_sha256","")
              val bytes=withContext(Dispatchers.IO){cachedProjectAsset(p,uploadedReferenceCacheKey(sha),"/api/v1/projects/$p/result/reference?sha256=$sha")}
              val bitmap=decodeStudioImage(bytes)?:error("The saved reference preview could not be decoded.")
              if(projectId==p && saved.optString("reference_sha256")==sha){referenceBitmap=bitmap;referenceBitmapSha=sha;referencePreviewUnavailable=false}
            } },
            onOpenPreview={bitmap,title->zoomFrames=emptyList();zoomBitmap=bitmap;zoomTitle=title}) }
          item { MediaUploadCard(title="Driving video",role="video",saved=videoSavedOnPc,savedPreview=frameBitmap,
            pendingPreview=pendingVideoBitmap,savedName=videoSavedName,pendingName=videoSelectionName,savedBytes=videoSavedBytes,
            pendingBytes=videoSelectionBytes,state=videoUploadState,pending=pendingVideoUpload,replaceConfirmation=videoReplaceConfirmation,
            transferBytes=videoTransferredBytes,transferTotal=videoTransferTotalBytes,previewUnavailable=videoPreviewUnavailable,
            videoWidth=if(pendingVideoUpload)videoSelectionWidth else videoSavedWidth,
            videoHeight=if(pendingVideoUpload)videoSelectionHeight else videoSavedHeight,
            durationMs=if(pendingVideoUpload)videoSelectionDurationMs else if(mediaFps>0)(totalFrames/mediaFps*1000).toLong() else 0L,
            onChoose={videoPicker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.VideoOnly))},
            onConfirmReplace={videoReplaceConfirmation=false;prefs.edit().putBoolean("videoReplaceConfirmation",false).apply();setMediaUploadState("video","ready")},
            onKeepCurrent={clearPendingMediaSelection("video",selectedMediaRevision("video"))},onCancel={cancelMediaUpload("video")},
            onRetry={val uri=videoUri;val revision=selectedMediaRevision("video");if(uri!=null && (videoStagedPath.isBlank()||!File(videoStagedPath).isFile))stagePickerSelection("video",uri,revision) else setMediaUploadState("video","ready")},
            onRetryPreview={ submitWork {
              val p=projectId
              val saved=withContext(Dispatchers.IO){api("GET","/api/v1/projects/$p")}
              val revision=saved.optString("video_revision","")
              val bytes=withContext(Dispatchers.IO){StudioApi.request(endpoint,token,"GET","/api/v1/projects/$p/frame/0")}
              val bitmap=decodeStudioImage(bytes)?:error("The saved video preview could not be decoded.")
              if(projectId==p && saved.optString("video_revision")==revision){frameBitmap=bitmap;frameBitmapVideoRevision=revision;videoPreviewUnavailable=false}
            } },
            onOpenPreview={bitmap,title->zoomFrames=emptyList();zoomBitmap=bitmap;zoomTitle=title}) }
          item {
            var showStorageDetails by remember { mutableStateOf(false) }
            TextButton(onClick={showStorageDetails=!showStorageDetails}) { Text(if(showStorageDetails) "Storage details  ▴" else "Storage details  ▾") }
            if(showStorageDetails) Text(if(encryptedPhoneUploads)
              "Original uploads on the PC use DPAPI AES-GCM encryption at rest. Derived previews and processing caches are separate and may not all use the same encryption."
              else "The connected companion does not advertise encrypted original uploads. Derived previews and processing caches may be stored separately.",
              Modifier.padding(horizontal=8.dp),style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
          }
        }
        if(wizardStep==1 && serverState!="PC connected") item {
          Text(if(pendingReferenceUpload||pendingVideoUpload)"Selected files are saved on this phone and will resume after the PC reconnects." else "Connect to the PC to choose and save media.",
            Modifier.padding(horizontal=8.dp),style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
        }
        if(wizardStep==6 && (!mediaReady || !currentFrameReady || referenceBitmap==null)) item {
          Card(Modifier.fillMaxWidth()) { Column(Modifier.padding(16.dp),verticalArrangement=Arrangement.spacedBy(8.dp)) {
            Text(if(busy) "Restoring your review" else "Review is waiting for the saved video preview",fontWeight=FontWeight.SemiBold)
            Text("Your project and choices are still saved. The Review page needs the current video frame and reference before it can show the render checklist.",style=MaterialTheme.typography.bodySmall)
            if(busy) LinearProgressIndicator(Modifier.fillMaxWidth())
            else Button(onClick={submitWork {
              val saved=withContext(Dispatchers.IO){api("GET","/api/v1/projects/$projectId")}
              if(saved.optString("video_path").isBlank() || saved.optString("video_path")=="null") error("This project has no loaded video. Return to Step 1 and load the selected media.")
              totalFrames=saved.optInt("frames",1).coerceAtLeast(1);mediaFps=saved.optDouble("fps",23.976).toFloat();mediaReady=true;loadChecklist(saved)
              val restoredVideoRevision=currentVideoRevision
              val preview=withContext(Dispatchers.IO){StudioApi.request(endpoint,token,"GET","/api/v1/projects/$projectId/frame/$currentFrame")}
              val restoredFrame=decodeStudioImage(preview) ?: error("The PC could not decode the saved video preview. Check the connection and retry.")
              if(currentVideoRevision==restoredVideoRevision){frameBitmap=restoredFrame;frameBitmapVideoRevision=restoredVideoRevision}
              val path=saved.optString("reference_path")
              if(path.isNotBlank() && path!="null" && referenceBitmap==null) {
                val sha=saved.optString("reference_sha256","")
                val image=withContext(Dispatchers.IO){cachedProjectAsset(projectId,uploadedReferenceCacheKey(sha),"/api/v1/projects/$projectId/result/reference?sha256=$sha")}
                referenceBitmap=decodeStudioImage(image);referenceBitmapSha=sha
              }
              status="Project review restored"
            }}) { Text("Restore saved review") }
          } }
        }
        if(wizardStep==3 && mediaReady && !currentFrameReady) item {
          Card(Modifier.fillMaxWidth()) { Row(Modifier.padding(16.dp),verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(12.dp)) {
            CircularProgressIndicator(modifier=Modifier.size(24.dp),strokeWidth=2.dp)
            Column { Text("Loading the selected video frame",fontWeight=FontWeight.SemiBold); Text("Your mask and clip stay saved while the preview loads.",style=MaterialTheme.typography.bodySmall) }
          } }
        }
        if(mediaReady && frameBitmap!=null && currentFrameReady) {
          if(wizardStep==3) {
          item { FlowStep("3","Person to replace",when { maskConfirmed -> "Reviewed and confirmed";maskReady -> "Tracking complete · review and send below";taps.any{it.include}->"Selection marked · build or rebuild the mask";else->"Tap the person in the video below" },maskConfirmed)
            Text("SCAIL uses your original video and this mask together. Blue marks the person to replace; the video supplies motion and background.",style=MaterialTheme.typography.bodyMedium)
            Text("Place Exclude dots on the person or area to leave unchanged, even if it is blue before correction. If the preview still shows it blue, SAM3 did not honor Exclude; keep the point there, retry the preview, or add another Exclude point.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
          }
          item { Row(horizontalArrangement=Arrangement.spacedBy(8.dp),modifier=Modifier.fillMaxWidth()) { FilterChip(selected=includeMode,onClick={includeMode=true},enabled=!busy,label={Text("Include")}); FilterChip(selected=!includeMode,onClick={includeMode=false},enabled=!busy,label={Text("Exclude")}) }
            Row(horizontalArrangement=Arrangement.spacedBy(8.dp)) { TextButton(onClick={if(taps.isNotEmpty()) {taps.removeAt(taps.lastIndex);localMaskPointsDirty=true;serverMaskReady=false;trackedSelection="";maskBitmap=null;approvedMaskSha="";maskAttachmentSha=""}},enabled=!busy && taps.isNotEmpty()){Text("Undo point")};TextButton(onClick={taps.clear();localMaskPointsDirty=true;serverMaskReady=false;trackedSelection="";maskBitmap=null;approvedMaskSha="";maskAttachmentSha=""},enabled=!busy && taps.isNotEmpty()){Text("Clear selection")} }
            Text(maskPointsSaveState,style=MaterialTheme.typography.bodySmall,color=if(maskPointsSaveState.startsWith("Could not")) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant)
          }
          val correctionsOnFrame=taps.withIndex().filter{it.value.frame==currentFrame}
          if(correctionsOnFrame.isNotEmpty()) item {
            Column(verticalArrangement=Arrangement.spacedBy(4.dp)) {
              Text("Frame ${currentFrame+1} corrections · tap a numbered point to remove it",style=MaterialTheme.typography.bodySmall)
              LazyRow(horizontalArrangement=Arrangement.spacedBy(6.dp)) {
                itemsIndexed(correctionsOnFrame,key={_,entry->"${entry.index}:${entry.value.x}:${entry.value.y}"}) { localIndex,entry ->
                  FilterChip(selected=false,onClick={
                    if(!busy && taps.getOrNull(entry.index)==entry.value) {
                      taps.removeAt(entry.index);localMaskPointsDirty=true;serverMaskReady=false;trackedSelection=""
                      maskBitmap=null;approvedMaskSha="";invalidateMaskAttachment();maskPointsSaveState="Saving removed correction…"
                      status="Removed correction point ${localIndex+1} on frame ${currentFrame+1}; preview this frame again."
                    }
                  },enabled=!busy,label={Text("Remove ${localIndex+1} · ${if(entry.value.include)"Include" else "Exclude"}")})
                }
              }
            }
          }
          item { TapPreview(bitmap=frameBitmap!!,mask=maskBitmap,points=taps,frame=currentFrame,onTap={x,y -> if(!busy && currentFrameReady && currentFrame in trimStartFrame..trimEndFrame){localMaskPointsDirty=true;maskPointsSaveState="Saving correction points…";serverMaskReady=false;trackedSelection="";maskBitmap=null;approvedMaskSha="";maskAttachmentSha="";taps.add(TapPoint(currentFrame,x,y,includeMode));status="Correction point added · saving to this project."}else if(!busy) status="The displayed frame is stale or outside the selected clip. Wait for the current video frame, then tap again."}) }
          item { Card(Modifier.fillMaxWidth()) { Column(Modifier.padding(14.dp),verticalArrangement=Arrangement.spacedBy(8.dp)) {
            Text(if(maskConfirmed) "✓ Person mask reviewed" else if(maskReady) "Tracked mask ready · review and send" else if(taps.any{it.include}) "Person marked · mask not ready" else "No person selected",fontWeight=FontWeight.Bold)
            Text(when { maskReady -> "Tracked mask · source frames ${serverMaskStartFrame+1}–${serverMaskEndFrame+1}. Review the blue area across the clip; corrections on frames ${serverMaskCorrectionFrames.joinToString { (it+1).toString() }}. New dots require rebuilding.";maskBitmap!=null -> "Preview shows the selected area in blue. Include must remain blue and Exclude must be clear after correction. If a point fails, SAM3 did not honor it; keep the correction in its intended area, retry/refine it, and review the preview before building the full mask.";taps.any{it.include}->"Dots mark your selection. Check each correction frame first: Include points must be blue and Exclude points must be clear after correction. The PC verifies both before full tracking. Then it tracks only frames ${trimStartFrame+1}–${trimEndFrame+1} (${trimEndFrame-trimStartFrame+1} frames).";else->"Tap inside the person, then check the correction frame before building their mask." },style=MaterialTheme.typography.bodySmall)
            if(maskOverlayError.isNotBlank()) {
              Text(maskOverlayError,color=MaterialTheme.colorScheme.error,style=MaterialTheme.typography.bodySmall)
              if(maskReady) TextButton(onClick={maskOverlayReload++},enabled=!busy){Text("Reload mask")}
            }
            if(maskReady) { Button(onClick={submitWork{val attachVideoRevision=api("GET","/api/v1/projects/$projectId").optString("video_revision","");val attachMaskSha=serverMaskSha;val attachStart=trimStartFrame;val attachEnd=trimEndFrame;val body=JSONObject().put("mediaRevision",currentMediaRevision).put("maskSha256",attachMaskSha).put("startFrame",attachStart).put("endFrame",attachEnd);val attached=withContext(Dispatchers.IO){api("POST","/api/v1/projects/$projectId/mask/attach",body)};maskAttachmentSha=attached.getString("attachmentSha256");maskAttachmentVideoRevision=attached.optString("videoRevision",attachVideoRevision);maskAttachmentMaskSha=attached.optString("maskSha256",attachMaskSha);maskAttachmentStartFrame=attached.optInt("startFrame",attachStart);maskAttachmentEndFrame=attached.optInt("endFrame",attachEnd);approvedMaskSha=attachMaskSha;status="Mask sent to render · verified for this video and clip."}},enabled=!busy && maskBitmap!=null && maskAttachmentSha.isBlank(),modifier=Modifier.fillMaxWidth()){Text(if(maskAttachmentSha.isNotBlank()) "Mask attached ✓" else "Send mask to render")}
            if(maskConfirmed) Text(if(maskAttachmentSha.isNotBlank()) "Complete · attached to ${trimEndFrame-trimStartFrame+1} selected frames." else "Review the overlay, then send it to the render.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.primary)
            } else Button(onClick={status="Saving points · SAM3 will track ${trimEndFrame-trimStartFrame+1} of $totalFrames selected frames";submitWork { submitMaskJob("/api/v1/projects/$projectId/track-mask","pendingTrackMaskKey");status="Mask for the selected clip is ready. Review the blue area, then send it to Render." }},enabled=!busy && taps.any{it.include && it.frame in trimStartFrame..trimEndFrame},modifier=Modifier.fillMaxWidth()){Text(if(busy && activeJob.isBlank())"Starting selected-range tracking…" else "Build mask · ${trimEndFrame-trimStartFrame+1} frames")}
            if(maskReady) TextButton(onClick={invalidateMaskAttachment();approvedMaskSha="";submitWork { submitMaskJob("/api/v1/projects/$projectId/track-mask","pendingTrackMaskKey") }},enabled=!busy){Text("Rebuild person mask")}
            TextButton(onClick={submitWork { submitMaskJob("/api/v1/projects/$projectId/mask-preview/$currentFrame","pendingMaskPreviewKey") }},enabled=!busy && taps.any{it.include && it.frame==currentFrame}){Text("Check correction frame")}
          } } }
          item { Row(verticalAlignment=Alignment.CenterVertically) { Text("Frame ${currentFrame+1}",modifier=Modifier.width(90.dp)); Slider(value=currentFrame.toFloat(),onValueChange={currentFrame=it.toInt().coerceIn(trimStartFrame,trimEndFrame)},valueRange=trimStartFrame.toFloat()..trimEndFrame.coerceAtLeast(trimStartFrame).toFloat(),modifier=Modifier.weight(1f)) } }
          }
          if(wizardStep==2) {
          item { OptionSection("Clip length",when(clipChoice){"full"->"Complete · full clip";"trim"->"Complete · selected trim";else->"To do · choose full clip or trim"}) {
            ChoiceRow("Full clip","Keep all $totalFrames source frames.",clipChoice=="full",!busy){invalidateMaskAttachment();clipChoice="full";partialTrimConfirmed=false;trimStartFrame=0;trimEndFrame=totalFrames-1;currentFrame=0}
            ChoiceRow("Trim clip","Select a shorter range. Review will ask you to confirm the partial render.",clipChoice=="trim",!busy && trimSupported){invalidateMaskAttachment();clipChoice="trim";partialTrimConfirmed=false;showClipTools=true}
          } }
          if(clipChoice=="trim") {
          item { Column(verticalArrangement=Arrangement.spacedBy(8.dp)) {
            Text("Choose the exact part to keep",fontWeight=FontWeight.SemiBold)
            Row(horizontalArrangement=Arrangement.spacedBy(8.dp)) {
              FilterChip(selected=trimPreviewEdge==0,onClick={trimPreviewEdge=0;currentFrame=trimStartFrame},label={Text("Start · frame ${trimStartFrame+1}")})
              FilterChip(selected=trimPreviewEdge==1,onClick={trimPreviewEdge=1;currentFrame=trimEndFrame},label={Text("End · frame ${trimEndFrame+1}")})
            }
            frameBitmap?.let { Image(it.asImageBitmap(),if(trimPreviewEdge==0)"First included frame" else "Last included frame",Modifier.fillMaxWidth().heightIn(min=220.dp,max=330.dp).clip(RoundedCornerShape(12.dp)).clickable{zoomFrames=emptyList();zoomBitmap=it;zoomTitle=if(trimPreviewEdge==0)"Trim start · frame ${trimStartFrame+1}" else "Trim end · frame ${trimEndFrame+1}"},contentScale=ContentScale.Fit) }
            Text("Previewing ${if(trimPreviewEdge==0)"start" else "end"} · frame ${currentFrame+1} of $totalFrames",style=MaterialTheme.typography.bodySmall)
            Row(verticalAlignment=Alignment.CenterVertically){Text("Keep",fontWeight=FontWeight.SemiBold,modifier=Modifier.weight(1f));Text("${trimStartFrame+1}–${trimEndFrame+1} / $totalFrames frames",style=MaterialTheme.typography.bodySmall)}
            RangeSlider(value=trimStartFrame.toFloat()..trimEndFrame.toFloat(),onValueChange={range->val nextStart=range.start.toInt().coerceIn(0,totalFrames-1);val nextEnd=range.endInclusive.toInt().coerceIn(nextStart,totalFrames-1);if(nextStart!=trimStartFrame||nextEnd!=trimEndFrame)invalidateMaskAttachment();clipChoice="trim";partialTrimConfirmed=false;trimStartFrame=nextStart;trimEndFrame=nextEnd;currentFrame=if(trimPreviewEdge==0)nextStart else nextEnd;prefs.edit().putInt("trimStartFrame",trimStartFrame).putInt("trimEndFrame",trimEndFrame).apply()},valueRange=0f..(totalFrames-1).coerceAtLeast(1).toFloat(),enabled=trimSupported)
            Row(horizontalArrangement=Arrangement.spacedBy(8.dp)) {
              OutlinedButton(onClick={trimStartFrame=(trimStartFrame-1).coerceAtLeast(0);currentFrame=trimStartFrame;invalidateMaskAttachment();partialTrimConfirmed=false;prefs.edit().putInt("trimStartFrame",trimStartFrame).apply()},enabled=trimSupported&&trimStartFrame>0){Text("Start −1 frame")}
              OutlinedButton(onClick={trimEndFrame=(trimEndFrame+1).coerceAtMost(totalFrames-1);currentFrame=trimEndFrame;trimPreviewEdge=1;invalidateMaskAttachment();partialTrimConfirmed=false;prefs.edit().putInt("trimEndFrame",trimEndFrame).apply()},enabled=trimSupported&&trimEndFrame<totalFrames-1){Text("End +1 frame")}
            }
            Text("Selected duration: ${"%.2f".format((trimEndFrame-trimStartFrame+1)/(mediaFps.coerceAtLeast(0.001f)))} s · ${trimEndFrame-trimStartFrame+1} frames",style=MaterialTheme.typography.bodySmall)
            OutlinedButton(onClick={invalidateMaskAttachment();clipChoice="full";partialTrimConfirmed=false;trimStartFrame=0;trimEndFrame=totalFrames-1;currentFrame=0;prefs.edit().putInt("trimStartFrame",0).putInt("trimEndFrame",totalFrames-1).apply()},enabled=trimSupported){Text("Use full clip")}
          } }
          }
          }
          if(wizardStep==4) {
          item { OptionSection("Appearance reference",when { approvedReferenceSha.isNotBlank() -> "Complete · exact prepared image and mask approved"; preparedReferenceStatus=="running" || preparedReferenceStatus=="queued" -> "Working · preparing reference"; preparedReferenceStatus=="ready" -> "Ready · inspect image and mask, then approve"; guideBitmap!=null -> "Ready · choose Qwen or original, then prepare"; showQwen -> "To do · generate and review Qwen guide"; else -> "To do · choose original photo or prepare with Qwen" }) {
            referenceBitmap?.let{Image(it.asImageBitmap(),"Original appearance reference",Modifier.fillMaxWidth().height(120.dp),contentScale=ContentScale.Fit)}
            ChoiceRow("Prepare with Qwen","Generate a scene-aligned guide, inspect it, then prepare and approve that exact image.",isCreationReferenceRouteSelected("guide",referenceRouteDirty,showQwen,preparedReferenceRoute,referenceChoice),!busy){referenceRouteDirty=true;showQwen=true;referenceChoice="";approvedReferenceSha=""}
            ChoiceRow("Use original photo","Prepare the original image and its mask locally. Inspect both before approval.",isCreationReferenceRouteSelected("original",referenceRouteDirty,showQwen,preparedReferenceRoute,referenceChoice),!busy){referenceRouteDirty=true;showQwen=false;referenceChoice="";approvedReferenceSha="";submitWork{queuePreparedReference("original")}}
          } }
          if(showQwen) item {
            Text("Rotate driving frame for Qwen",fontWeight=FontWeight.SemiBold)
            Text("Rotate until the person is upright. The guide is returned to the video's original orientation before review and rendering.",style=MaterialTheme.typography.bodySmall)
            val lightPreview=remember(frameBitmap) {
              frameBitmap?.let { bitmap ->
                val scale=(832f/maxOf(bitmap.width,bitmap.height)).coerceAtMost(1f)
                if(scale==1f) bitmap else android.graphics.Bitmap.createScaledBitmap(bitmap,(bitmap.width*scale).toInt().coerceAtLeast(1),(bitmap.height*scale).toInt().coerceAtLeast(1),true)
              }
            }
            val rotatedPreview=remember(lightPreview,qwenFrameRotation) {
              lightPreview?.let { bitmap ->
                if(qwenFrameRotation==0) bitmap else android.graphics.Bitmap.createBitmap(bitmap,0,0,bitmap.width,bitmap.height,android.graphics.Matrix().apply { postRotate(qwenFrameRotation.toFloat()) },true)
              }
            }
            rotatedPreview?.let { Image(it.asImageBitmap(),"Driving frame rotated $qwenFrameRotation degrees clockwise",Modifier.fillMaxWidth().height(210.dp),contentScale=ContentScale.Fit) }
            Row(horizontalArrangement=Arrangement.spacedBy(8.dp),verticalAlignment=Alignment.CenterVertically) {
              OutlinedButton(onClick={qwenFrameRotation=(qwenFrameRotation+270)%360;prefs.edit().putInt("qwenRotation:$projectId",qwenFrameRotation).apply()},enabled=!busy && qwenRotationSupported){Text("Rotate left")}
              OutlinedButton(onClick={qwenFrameRotation=(qwenFrameRotation+90)%360;prefs.edit().putInt("qwenRotation:$projectId",qwenFrameRotation).apply()},enabled=!busy && qwenRotationSupported){Text("Rotate right")}
              Text("$qwenFrameRotation°")
            }
            if(!qwenRotationSupported) Text("Update the PC companion to enable rotation.",style=MaterialTheme.typography.bodySmall)
            OutlinedTextField(qwenAppearance,{qwenAppearance=it; val key="qwenAppearance:$projectId:$currentMediaRevision"; prefs.edit().putString(key,it).apply()},label={Text("Appearance cues (optional)")},placeholder={Text("For example: long curly dark hair, black T-shirt, blue jeans, black boots")},supportingText={Text("If Qwen keeps the driving person, describe the reference's visible traits and say to replace the person completely.")},modifier=Modifier.fillMaxWidth(),minLines=2,maxLines=3,enabled=!busy)
            Button(onClick={submitWork { savePoints(); val runSeed=advanceQwenSeed(); val response=withContext(Dispatchers.IO){api("POST","/api/v1/projects/$projectId/prepare",qwenRequest(runSeed))}; status="Preparing Qwen guide from frame ${currentFrame+1} · seed $runSeed"; pollJob(response.getString("jobId")) }},enabled=!busy && maskConfirmed,modifier=Modifier.fillMaxWidth()){Text("Generate guide · seed $qwenSeed")}
          }
        if(guideBitmap!=null && (showQwen || referenceChoice=="guide")) {
          item { Text("Review the Qwen reference",fontWeight=FontWeight.Bold); Text("The driving frame supplies pose, scene, position and framing. The uploaded photo supplies identity and clothing. Approve only if the guide shows the intended person integrated at the driver's size and location; reject an unchanged driver or a small extra person.",style=MaterialTheme.typography.bodySmall) }
          item { Column(verticalArrangement=Arrangement.spacedBy(8.dp)) { Row(horizontalArrangement=Arrangement.spacedBy(6.dp)){listOf("Original","Driving frame","Qwen result").forEachIndexed{i,label->FilterChip(selected=qwenReviewTab==i,onClick={qwenReviewTab=i},label={Text(label)})} };val chosen=when(qwenReviewTab){0->referenceBitmap;1->frameBitmap;else->guideBitmap};val title=listOf("Original photo","Driving frame","Qwen result")[qwenReviewTab];Text(title,fontWeight=FontWeight.SemiBold);chosen?.let{Image(it.asImageBitmap(),null,Modifier.fillMaxWidth().heightIn(min=260.dp,max=420.dp).clip(RoundedCornerShape(12.dp)).clickable{zoomFrames=emptyList();zoomBitmap=it;zoomTitle=title},contentScale=ContentScale.Fit)};Text("Tap to open full screen and zoom.",style=MaterialTheme.typography.bodySmall) } }
          item { Text("Guide ${guideSha256.take(12)} · seed $lastQwenSeed · frame ${currentFrame+1}",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant) }
          item { if(qwenReviewTab!=2) Text("Switch to Qwen result before approving it. The approval button stays disabled while another image is shown.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.error) }
          item { Row(horizontalArrangement=Arrangement.spacedBy(8.dp)) { Button(onClick={submitWork { queuePreparedReference("guide") }},enabled=!busy && qwenReviewTab==2 && guideBitmap!=null && guideSha256.isNotBlank() && guideJobId.isNotBlank(),modifier=Modifier.weight(1f)){Text("Prepare this Qwen result")}; OutlinedButton(onClick={submitWork { queuePreparedReference("original");showQwen=false }},enabled=!busy,modifier=Modifier.weight(1f)){Text("Prepare original photo")} } }
          item { Row(horizontalArrangement=Arrangement.spacedBy(8.dp),verticalAlignment=Alignment.CenterVertically) { OutlinedButton(onClick={submitWork { savePoints(); val runSeed=advanceQwenSeed(); val response=withContext(Dispatchers.IO){api("POST","/api/v1/projects/$projectId/prepare",qwenRequest(runSeed))};status="Regenerating from frame ${currentFrame+1} · new seed $runSeed";pollJob(response.getString("jobId")) }},enabled=!busy && maskConfirmed,modifier=Modifier.weight(1f)){Text("Regenerate · seed $qwenSeed")}; if(lastQwenSeed>=0) TextButton(onClick={submitWork { savePoints(); val repeated=lastQwenSeed; val response=withContext(Dispatchers.IO){api("POST","/api/v1/projects/$projectId/prepare",qwenRequest(repeated))};status="Repeating guide seed $repeated from frame ${currentFrame+1}";pollJob(response.getString("jobId")) }},enabled=!busy && maskConfirmed){Text("Repeat $lastQwenSeed")} } }
        }
        if(wizardStep==4 && preparedReferenceId.isNotBlank()) {
          item { Card(Modifier.fillMaxWidth()) { Column(Modifier.padding(14.dp),verticalArrangement=Arrangement.spacedBy(10.dp)) {
            Text("Prepared reference · ${preparedReferenceRoute}",fontWeight=FontWeight.Bold)
            Text(when(preparedReferenceStatus){"queued","running"->"Preparing the selected image and finding its person mask. You can leave this screen; the PC keeps working.";"ready"->if(approvedReferenceSha==preparedReferenceImageSha && approvedReferenceSha.isNotBlank())"Approved ✓ · image ${preparedReferenceImageSha.take(12)} · mask ${preparedReferenceMaskSha.take(12)}" else "Inspect the exact image and mask that SCAIL will receive.";"failed"->if(preparedReferenceError.contains("changed while preparation was queued",ignoreCase=true))"The photo changed while this preparation was waiting. Prepare the current photo; corrections from the previous photo are cleared." else "Preparation failed. Add correction points or choose another image, then rebuild.";else->"Reference preparation status: $preparedReferenceStatus"},style=MaterialTheme.typography.bodySmall)
            if(preparedReferenceStatus=="ready" && preparedReferenceBitmap!=null) {
              Row(horizontalArrangement=Arrangement.spacedBy(8.dp)) {
                FilterChip(selected=preparedReferenceEditorMode,onClick={preparedReferenceEditorMode=true;showPreparedMask=false},enabled=preparedReferenceSourceBitmap!=null,label={Text("Edit mask")})
                FilterChip(selected=!preparedReferenceEditorMode && !showPreparedMask,onClick={preparedReferenceEditorMode=false;showPreparedMask=false},label={Text("SCAIL image")})
                FilterChip(selected=!preparedReferenceEditorMode && showPreparedMask,onClick={preparedReferenceEditorMode=false;showPreparedMask=true},label={Text("SCAIL mask")})
              }
              if(preparedReferenceEditorMode) {
                Row(horizontalArrangement=Arrangement.spacedBy(8.dp)) {
                  FilterChip(selected=preparedReferenceIncludeMode,onClick={preparedReferenceIncludeMode=true},label={Text("Add area")})
                  FilterChip(selected=!preparedReferenceIncludeMode,onClick={preparedReferenceIncludeMode=false},label={Text("Remove area")})
                  TextButton(onClick={if(preparedReferencePoints.isNotEmpty()){preparedReferencePoints.removeAt(preparedReferencePoints.lastIndex);persistReferenceCorrectionDraft()}}){Text("Undo")}
                  TextButton(onClick={if(preparedReferencePoints.isNotEmpty()){preparedReferencePoints.clear();persistReferenceCorrectionDraft()}}){Text("Clear")}
                }
              }
              Box(Modifier.fillMaxWidth().aspectRatio(832f/480f).clip(RoundedCornerShape(10.dp)).then(if(preparedReferenceEditorMode)Modifier.pointerInput(preparedReferenceId,preparedReferencePoints.size,preparedReferenceIncludeMode){detectTapGestures(onTap={tap->
                val w=size.width.coerceAtLeast(1);val h=size.height.coerceAtLeast(1)
                preparedReferencePoints.add(TapPoint(0,(tap.x/w).coerceIn(0f,1f),(tap.y/h).coerceIn(0f,1f),preparedReferenceIncludeMode))
                persistReferenceCorrectionDraft()
              })}else Modifier)) {
                when {
                  preparedReferenceEditorMode -> preparedReferenceSourceBitmap?.let { Image(it.asImageBitmap(),"Original image for mask editing",Modifier.fillMaxSize(),contentScale=ContentScale.Fit) }
                  showPreparedMask -> preparedReferenceMaskBitmap?.let { Image(it.asImageBitmap(),"Exact SCAIL semantic mask",Modifier.fillMaxSize(),contentScale=ContentScale.Fit) }
                  else -> preparedReferenceBitmap?.let { Image(it.asImageBitmap(),"Exact SCAIL prepared reference",Modifier.fillMaxSize(),contentScale=ContentScale.Fit) }
                }
                if(preparedReferenceEditorMode && preparedReferenceEditableMaskBitmap!=null) Image(preparedReferenceEditableMaskBitmap!!.asImageBitmap(),"Editable mask overlay",Modifier.fillMaxSize(),contentScale=ContentScale.Fit,alpha=.46f)
                if(preparedReferenceEditorMode) androidx.compose.foundation.Canvas(Modifier.fillMaxSize()) { preparedReferencePoints.forEach { pt->drawCircle(if(pt.include)androidx.compose.ui.graphics.Color(0xff61c8ff) else androidx.compose.ui.graphics.Color(0xffff6b6b),radius=10.dp.toPx(),center=androidx.compose.ui.geometry.Offset(pt.x*size.width,pt.y*size.height)) } }
              }
              if(preparedReferenceEditorMode) {
                Text("The full-color source stays visible. Add area on a missed accessory or Remove area on spill; anchors are applied to the mask when you rebuild.",style=MaterialTheme.typography.bodySmall)
                if(preparedReferenceCorrectionsDirty) Text("${preparedReferencePoints.size} correction${if(preparedReferencePoints.size==1)"" else "s"} waiting to apply. Rebuild before approval.",color=MaterialTheme.colorScheme.tertiary,style=MaterialTheme.typography.bodySmall)
              } else if(preparedReferenceSourceBitmap==null) Text("This older prepared reference has no editable source preview. Rebuild image and mask once to enable accessory corrections.",style=MaterialTheme.typography.bodySmall)
              OutlinedButton(onClick={zoomFrames=emptyList();zoomBitmap=preparedReferenceBitmap;zoomTitle="Prepared reference · ${preparedReferenceRoute}"},modifier=Modifier.fillMaxWidth()){Text("Open prepared image full screen")}
              Row(horizontalArrangement=Arrangement.spacedBy(8.dp)) { OutlinedButton(onClick={referenceFit=if(referenceFit.startsWith("Fill"))"Preserve full photo" else "Fill canvas (crop)";preparedReferencePoints.clear();preparedReferenceCorrectionsDirty=false;submitWork{queuePreparedReference(preparedReferenceRoute)}},enabled=!busy,modifier=Modifier.weight(1f)){Text(if(referenceFit.startsWith("Fill"))"Preserve full photo" else "Cover / crop")};Button(onClick={submitWork{queuePreparedReference(preparedReferenceRoute)}},enabled=!busy,modifier=Modifier.weight(1f)){Text(if(preparedReferenceCorrectionsDirty)"Apply corrections · rebuild" else "Rebuild image and mask")} }
              Button(onClick={submitWork{approvePreparedReference()}},enabled=!busy && approvedReferenceSha.isBlank() && !preparedReferenceCorrectionsDirty,modifier=Modifier.fillMaxWidth()){Text(if(preparedReferenceCorrectionsDirty)"Rebuild corrections before approval" else if(approvedReferenceSha.isNotBlank())"Reference approved ✓" else "Approve this exact reference")}
              if(approvedReferenceSha.isNotBlank()) Text("Route: $preparedReferenceRoute · prepared image and semantic mask hashes are locked to this approval.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.primary)
            }
            if(preparedReferenceStatus=="failed") Button(onClick={submitWork{queuePreparedReference(preparedReferenceRoute)}},enabled=!busy && preparedReferenceRoute in listOf("original","guide"),modifier=Modifier.fillMaxWidth()){Text(if(preparedReferenceError.contains("changed while preparation was queued",ignoreCase=true))"Prepare current photo" else "Retry preparation")}
          } } }
        }
          }
          if(wizardStep==5) {
          item { OptionSection("FaceForge",when(faceDecision){"none"->"Complete · no face replacement";"later"->"Complete · deferred to Results";"auto"->"Complete · apply after render";else->"To do · choose FaceForge or None"}) {
            ChoiceRow("None · keep the generated face","Save only the generated video.",faceDecision=="none",!busy){faceDecision="none";faceChoice="Off"}
            ChoiceRow("Apply a FaceForge identity after render","The PC targets the person marked in Step 3. If it cannot match that person with confidence, it pauses for recovery.",faceDecision=="auto",!busy){if(faceDecision!="auto")faceChoice="Off";faceDecision="auto"}
            if(faceDecision=="auto") {
              CacheMenu(faceChoice,listOf("Off","Use reference photo’s face",*faceModels.toTypedArray()),"Choose FaceForge identity") { faceChoice=it }
              FaceIdentityPreview(endpoint,token,faceChoice,"",preparedReferenceBitmap) { bitmap,title->zoomFrames=emptyList();zoomBitmap=bitmap;zoomTitle=title }
              if(faceChoice!="Off" && faceChoice!="Use reference photo’s face") {
                ChoiceRow("Swap all female faces","Use the selected FaceForge model for every detected female face. No per-face choice is needed in Results.",faceTargetMode=="all_female",!busy){faceTargetMode="all_female"}
                ChoiceRow("Swap only the selected person","Use the tracked person from Step 3; Results may ask you to choose a detected face if the match is ambiguous.",faceTargetMode=="selected_actor",!busy){faceTargetMode="selected_actor"}
              }
              Text(if(faceForgeReady) "FaceForge ready · selected identity: $faceChoice" else "FaceForge ${faceForgeState.replaceFirstChar{it.uppercase()}} · selected identity: $faceChoice",style=MaterialTheme.typography.bodySmall,color=if(faceForgeReady)MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error)
              if(!faceForgeReady) Button(onClick={submitWork { val started=api("POST","/api/v1/services/faceforge/start"); faceForgeState=started.optString("state","starting"); status=started.optString("message","Starting FaceForge Bridge"); repeat(30){delay(2000);val caps=api("GET","/api/v1/capabilities");faceForgeReady=caps.optBoolean("faceForgeReady",false);faceForgeState=caps.optString("faceForgeState",if(faceForgeReady)"ready" else "offline");if(faceForgeReady){status="FaceForge Bridge is ready";return@submitWork}}; if(!faceForgeReady)status="FaceForge is still starting. Check Jobs for details." }},enabled=!busy,modifier=Modifier.fillMaxWidth()){Text(if(faceForgeState=="starting")"Check FaceForge startup" else "Start FaceForge Bridge")}
            }
            Text("Face replacement and its identity are chosen here before rendering. Results will show the finished video.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
          } }
          item { OptionSection("Upscaling",when(finishingChoice){"none"->"Complete · no upscaling";"upscale"->if(faceDecision=="auto")"Complete · FaceForge and 2×" else "Complete · automatic 2× finishing";else->"To do · choose 2× upscaling or None"}) {
            ChoiceRow("2× upscaling","Automatically finish on the PC, even when the app is closed.",finishingChoice=="upscale",!busy){finishingChoice="upscale"}
            ChoiceRow("None · no upscaling","Keep the generated resolution. You can upscale later.",finishingChoice=="none",!busy){finishingChoice="none"}
          } }
          }
        }
        if(mediaReady && frameBitmap!=null && wizardStep==6) {
        item { FlowStep("6","Review and render",if(checklist.ready && maskAttachmentSha.isNotBlank()) "All six checks complete" else "Finish the remaining checks above",checklist.ready && maskAttachmentSha.isNotBlank())
          Card(Modifier.fillMaxWidth()) { Column(Modifier.padding(14.dp),verticalArrangement=Arrangement.spacedBy(6.dp)) {
            Text("Completion check",fontWeight=FontWeight.Bold)
            checklist.checks.forEachIndexed { i,(title,complete) -> CompletionCheck(if(i==1)"Person mask sent to render" else title,if(i==1)complete && maskAttachmentSha.isNotBlank() else complete) }
            HorizontalDivider()
            Text("This render will use",fontWeight=FontWeight.Bold)
            val chosenFrames=trimEndFrame-trimStartFrame+1
            Text(if(clipChoice=="full") "Video: FULL CLIP · $chosenFrames/$totalFrames frames · ${"%.2f".format(chosenFrames/mediaFps.coerceAtLeast(.001f))} s" else "Video: PARTIAL TRIM · frames ${trimStartFrame+1}–${trimEndFrame+1} of $totalFrames · ${"%.2f".format(chosenFrames/mediaFps.coerceAtLeast(.001f))} s",color=if(clipChoice=="full") MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error,fontWeight=FontWeight.SemiBold)
            if(clipChoice=="trim") Row(verticalAlignment=Alignment.CenterVertically) { Checkbox(checked=partialTrimConfirmed,onCheckedChange={partialTrimConfirmed=it},enabled=!busy); Text("I understand this renders only $chosenFrames of $totalFrames frames. For the whole video, go back and choose Full clip.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.error) }
            Text(if(maskConfirmed) "✓ Person: your reviewed blue mask" else "Person: review and confirm the tracked mask",color=if(maskConfirmed) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error)
            Text("Reference route: "+when { guideBitmap!=null && referenceChoice.isBlank()->"Qwen guide needs approval";referenceChoice=="guide"->"approved Qwen guide · ${guideSha256.take(12)}";else->"original photo · experimental · ${originalReferenceSha256.take(12)}" })
            val exactReference=preparedReferenceBitmap
            Text("Reference framing: $referenceFit")
            exactReference?.let { Image(it.asImageBitmap(),"Reference framing preview",Modifier.fillMaxWidth().aspectRatio(832f/480f).clip(RoundedCornerShape(10.dp)).clickable{zoomFrames=emptyList();zoomBitmap=it;zoomTitle="Reference framing preview"},contentScale=if(referenceFit.startsWith("Fill"))ContentScale.Crop else ContentScale.Fit) }
            if(referenceFit.startsWith("Fill")) Text("This experimental option crops the top and bottom of portrait photos to fill the landscape canvas. Inspect the preview before rendering.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.error)
            Text("Tap the reference to inspect it full screen. Confirm this is the person you want in the video.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
            Text("Render: $stepCount steps · $resolution · $cache · $lora")
            Text("Export: Standard generated video")
            Text("FaceForge: "+when(faceDecision){"none"->"None";"later"->"choose later in Results";"auto"->"${faceChoice} · ${if(faceChoice!="Use reference photo’s face")faceTargetMode.replace('_',' ') else "selected person"} · apply after render";else->"not chosen"})
            Text("Finishing: "+when(finishingChoice){"none"->"None · raw video";"upscale"->"automatic 2× upscaling";else->"not chosen"})
            if(!checklist.ready) Text("Still needed: "+checklist.missing.joinToString(", "),style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.error)
          } }
          TextButton(onClick={showAdvanced=!showAdvanced}){Text(if(showAdvanced) "Hide advanced settings" else "Advanced settings · steps, cache, LoRA and FaceForge")}
        }
        if(showAdvanced) {
        item { Text("Advanced render settings",fontWeight=FontWeight.Bold); PresetMenu(preset,listOf("Fast 480p · 8 steps · experimental (no adapter/cache)","Medium · 12 steps · LightX2V rank-128 + TeaCache 1.5× (experimental)","LightX2V rank-128 · experimental","Original Quality · 40 steps")){selected->preset=selected;when{selected.startsWith("Original")-> {stepCount="40";cfgValue="5";shiftValue="3";cache="Off";lora="None"};selected.startsWith("Medium")-> {stepCount="12";cfgValue="1";shiftValue="1";cache="TeaCache 1.5×";lora="LightX2V rank-128 · experimental"};selected.startsWith("LightX2V")-> {stepCount="8";cfgValue="1";shiftValue="1";cache="Off";lora="LightX2V rank-128 · experimental"};else-> {stepCount="8";cfgValue="1";shiftValue="1";cache="Off";lora="None"}}}; CacheMenu(referenceFit,listOf("Preserve full photo","Fill canvas · crop portrait"),"Reference framing"){referenceFit=it}; CacheMenu(resolution,listOf("832×480","640×384 · preview"),"Generation size"){resolution=it;preset="Custom"}; CacheMenu(cache,listOf("Off","TeaCache 1.5×","TeaCache 1.75×","MagCache 1.5×"),"Cache acceleration"){cache=it;preset="Custom"}; CacheMenu(lora,loraOptions,"Acceleration LoRA"){lora=it;preset="Custom"}; Text("Medium uses 12 steps, LightX2V rank-128 and TeaCache 1.5×; this combination is experimental and needs visual review. Fast 480p and acceleration options are experimental. Original Quality remains the known-good fallback.",style=MaterialTheme.typography.bodySmall); if(!faceForgeReady) Text("FaceForge is currently unavailable. You can render and upscale, then add a face later.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.error) }
        item { OutlinedButton(onClick={submitWork { val list=withContext(Dispatchers.IO){api("GET","/api/v1/face-library")}; val faces=list.optJSONArray("faces")?:JSONArray(); faceModels=(0 until faces.length()).map{faces.getJSONObject(it).optString("name")}; faceForgeReady=list.optBoolean("ready",false); faceForgeState=if(faceForgeReady)"ready" else "offline"; status=if(faceForgeReady) "FaceForge face list refreshed" else list.optString("message","FaceForge is offline") }},enabled=!busy){Text("Refresh FaceForge identities")} }
        item { Row(horizontalArrangement=Arrangement.spacedBy(8.dp)){ OutlinedTextField(stepCount,{stepCount=it.filter(Char::isDigit);preset="Custom"},label={Text("Steps")},modifier=Modifier.weight(1f),singleLine=true); OutlinedTextField(seedValue,{seedValue=it.filter(Char::isDigit);preset="Custom"},label={Text("Seed")},modifier=Modifier.weight(1f),singleLine=true) }; Row(horizontalArrangement=Arrangement.spacedBy(8.dp)){ OutlinedTextField(cfgValue,{cfgValue=it;preset="Custom"},label={Text("CFG")},modifier=Modifier.weight(1f),singleLine=true); OutlinedTextField(shiftValue,{shiftValue=it;preset="Custom"},label={Text("Shift")},modifier=Modifier.weight(1f),singleLine=true); OutlinedTextField(loraStrength,{loraStrength=it;preset="Custom"},label={Text("LoRA strength")},modifier=Modifier.weight(1f),singleLine=true) }; OutlinedTextField(renderPrompt,{renderPrompt=it;preset="Custom"},label={Text("Describe the finished video")},supportingText={Text("Describe visible appearance and clothing from the approved reference, plus the source action. SCAIL uses this as a caption for the completed scene.")},modifier=Modifier.fillMaxWidth(),minLines=2,maxLines=4); Text("Fast uses fewer steps. LoRA and cache combinations remain experimental; inspect identity, clothing and motion before choosing a default.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant) }
        }
        item { Button(onClick={submitWork {
          if(!checklist.ready || maskAttachmentSha.isBlank() || (clipChoice=="trim" && !partialTrimConfirmed)) error("Complete all setup checks, send the mask, and confirm any partial trim.")
          if(faceDecision=="auto" && (!faceForgeReady || faceChoice=="Off")) error("Choose a FaceForge identity and make sure the PC FaceForge service is ready.")
          if(faceDecision=="auto" && !durableFacePipeline) error("Update the PC companion before using automatic FaceForge with this app version.")
          val choice=referenceChoice
          val cacheId=when(cache){"Off"->"off";"TeaCache 1.5×"->"tea_15";"MagCache 1.5×"->"mag_15";else->"tea_175"}
          val loraId=when { lora.startsWith("None")->"none";lora.contains("64")->"rank64";else->"rank128" }
          val presetId=when { preset.startsWith("Original") -> "original_quality"; preset.startsWith("Medium") && stepCount=="12" && cfgValue=="1" && shiftValue=="1" && cache=="TeaCache 1.5×" && lora.contains("128") -> "medium_480p"; preset.startsWith("LightX2V") && lora.contains("128") && cache=="Off" && stepCount=="8" -> "experimental_lora"; preset.startsWith("Fast") && lora=="None" && cache=="Off" && stepCount=="8" && cfgValue=="1" && shiftValue=="1" && resolution=="832×480" -> "fast_480p"; else -> "custom" }
          val canvas=if(resolution.startsWith("640"))"640x384" else "832x480"
          val autoFace=faceDecision=="auto"
          val sourceFace=autoFace && faceChoice=="Use reference photo’s face"
          val model=faceChoice.takeIf{autoFace && it!="Off" && it!="Use reference photo’s face"}
          val body=JSONObject().put("exportMode","generated").put("faceModel",model?:JSONObject.NULL).put("sourceFace",sourceFace).put("faceTargetMode",if(model!=null)faceTargetMode else "selected_actor").put("standbyOnly",true).put("referenceChoice",choice).put("referenceFit",if(referenceFit.startsWith("Fill"))"cover" else "preserve").put("preset",presetId).put("cache",cacheId).put("lora",loraId).put("resolution",canvas).put("steps",stepCount.toIntOrNull()?:8).put("seed",seedValue.toIntOrNull()?:42017).put("cfg",cfgValue.toDoubleOrNull()?:1.0).put("shift",shiftValue.toDoubleOrNull()?:1.0).put("loraStrength",loraStrength.toDoubleOrNull()?:1.0).put("prompt",renderPrompt).put("requireTrackedMask",true).put("autoUpscale",autoUpscale).put("requireChecklist",true).put("creationChecklist",JSONObject().put("mediaRevision",currentMediaRevision).put("maskSha256",approvedMaskSha).put("maskAttachmentSha256",maskAttachmentSha).put("referenceSha256",approvedReferenceSha).put("clipChoice",clipChoice).put("referenceChoice",referenceChoice).put("faceChoice",faceDecision).put("faceTargetMode",faceTargetMode).put("finishChoice",finishingChoice).put("partialTrimConfirmed",partialTrimConfirmed))
          body.put("orchestratedFinishing",true)
          if(trimSupported){body.put("startFrame",trimStartFrame);body.put("endFrame",trimEndFrame)}
          val fingerprint=MessageDigest.getInstance("SHA-256").digest(body.toString().toByteArray()).joinToString(""){"%02x".format(it)}
          val existingFingerprint=prefs.getString("pendingRenderFingerprint","")?:""
          val key=if(existingFingerprint==fingerprint) prefs.getString("pendingRenderKey",null)?:UUID.randomUUID().toString() else UUID.randomUUID().toString()
          prefs.edit().putString("pendingRenderFingerprint",fingerprint).putString("pendingRenderKey",key).putString("pendingRenderProjectId",projectId).putString("pendingRenderBody",body.toString()).apply()
          if(!renderStandbySupported) error("Update the PC companion to use the separate render standby queue.")
          status="Saving this prepared render in the standby queue…"
          val res=withContext(Dispatchers.IO){api("POST","/api/v1/projects/$projectId/render",body,mapOf("Idempotency-Key" to key))}
          val standbyId=res.getString("standbyId")
          prefs.edit().remove("pendingRenderFingerprint").remove("pendingRenderKey").remove("pendingRenderProjectId").remove("pendingRenderBody").apply()
          val rows=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/render-standby").decodeToString())}
          standbyRenders=(0 until rows.length()).map{rows.getJSONObject(it)}
          status="Ready in Render Queue · ${standbyId.take(8)}. Continue preparing another project, then start renders from Queue."
          tab=2
        }},enabled=!busy && renderStandbySupported && checklist.ready && maskAttachmentSha.isNotBlank() && (clipChoice!="trim" || partialTrimConfirmed),modifier=Modifier.fillMaxWidth()){Text("Add to render queue")}; if(!renderStandbySupported) Text("Update the PC companion to enable the separate render standby queue.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.error); if(maskAttachmentSha.isBlank()) Text("Send the reviewed mask in Step 3 to enable rendering.",color=MaterialTheme.colorScheme.error); if(activeJob.isNotBlank()) Text("Job $activeJob",fontSize=11.sp,color=MaterialTheme.colorScheme.onSurfaceVariant) }
        }
      }
      1 -> LazyColumn(Modifier.fillMaxSize().padding(padding).padding(16.dp),verticalArrangement=Arrangement.spacedBy(12.dp)) {
        item { Text("Jobs",style=MaterialTheme.typography.headlineSmall,fontWeight=FontWeight.Bold); Text(if(serverState=="PC connected") "PC connected · jobs refresh every 5 seconds" else status) }
        item { OutlinedButton(onClick={submitWork { val a=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/jobs").decodeToString())}; jobs=(0 until a.length()).map{a.getJSONObject(it)}; status="Jobs refreshed" }}){Text("Refresh")}; LinearProgressIndicator(progress={progress},modifier=Modifier.fillMaxWidth()) }
        items(jobs){job ->
          val jobStatus=job.optString("status")
          val fraction=job.optDouble("progress",0.0).toFloat().coerceIn(0f,1f)
          val stage=job.optString("stage").replace('_',' ').replace('-',' ').replaceFirstChar{it.uppercase()}
          val started=job.optDouble("started",0.0)
          val ended=job.optDouble("ended",0.0)
          val elapsed=if(started>0) (((if(ended>0) ended else System.currentTimeMillis()/1000.0)-started).toLong().coerceAtLeast(0)) else 0L
          val elapsedText=if(elapsed>=3600) "${elapsed/3600}h ${(elapsed%3600)/60}m" else if(elapsed>=60) "${elapsed/60}m ${elapsed%60}s" else "${elapsed}s"
          val cancelling=jobStatus=="running" && job.optBoolean("cancelRequested")
          val progressLabel=when{cancelling->" · stopping";jobStatus=="running"->" · ~${(fraction*100).toInt()}% overall est.";jobStatus=="complete"->" · 100%";else->""}
          val failureText=job.optString("error").ifBlank { job.optString("message") }
          Card(Modifier.fillMaxWidth()){
            Column(Modifier.padding(14.dp),verticalArrangement=Arrangement.spacedBy(6.dp)){
              Text(when(job.optString("kind")){"track"->"Build person mask";"mask_preview"->"Check one frame";"qwen"->"Prepare Qwen guide";"reference_prepare"->"Prepare reference image and mask";"render"->"Render replacement video";"face_scan"->"Detect faces";"finish"->"Finish video";else->job.optString("kind")},fontWeight=FontWeight.Bold)
              Text("${if(cancelling) "Cancelling" else jobStatus.replaceFirstChar{it.uppercase()}} · ${stage.replaceFirstChar{it.uppercase()}}$progressLabel")
              Text(
                if(jobStatus=="failed" || jobStatus=="canceled") failureText else withoutEmbeddedEta(job.optString("message")).ifBlank { if(jobStatus=="queued") "Waiting for the GPU worker" else "Waiting for stage update" },
                style=if(jobStatus=="running") MaterialTheme.typography.titleSmall else MaterialTheme.typography.bodyMedium,
                color=if(jobStatus=="running") MaterialTheme.colorScheme.primary else if(jobStatus=="failed") MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface
              )
              Text("Requested by ${job.optString("clientOriginLabel").ifBlank { "Source unknown" }}",style=MaterialTheme.typography.labelMedium,color=MaterialTheme.colorScheme.primary)
              if(job.optString("taskDetails").isNotBlank()) Text(job.optString("taskDetails"),style=MaterialTheme.typography.bodySmall,fontWeight=FontWeight.Medium)
              if(job.optString("inputSummary").isNotBlank()) Text(job.optString("inputSummary"),style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
              if(jobStatus=="queued") LinearProgressIndicator(modifier=Modifier.fillMaxWidth())
              else if(jobStatus=="running") LinearProgressIndicator(progress={fraction},modifier=Modifier.fillMaxWidth())
              if(jobStatus in listOf("running","complete","failed","canceled")) Text("Elapsed: $elapsedText",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
              if(jobStatus in listOf("failed","canceled","interrupted")) TextButton(onClick={
                val supplied=job.optJSONArray("recoverySteps")
                val steps=if(supplied!=null) (0 until supplied.length()).map{supplied.optString(it)}.filter{it.isNotBlank()} else emptyList()
                recoveryDialog=if(steps.isNotEmpty()) RecoveryGuide(
                  job.optString("recoveryTitle").ifBlank{"How to recover this job"},steps,job.optString("recoveryAction").ifBlank{"Follow these steps before retrying"}
                ) else recoveryGuideFor(failureText)
              }){Text("How to fix")}
              if(job.optBoolean("diagnosticAvailable")) Text("Technical traceback is saved on the PC for support.",style=MaterialTheme.typography.bodySmall)
              val cancelJobId=job.optString("id")
              val cancelPending=cancelJobId in pendingCancellationIds
              if(jobStatus in listOf("queued","running") && !cancelling) TextButton(enabled=!cancelPending,onClick={
                if(cancelJobId !in pendingCancellationIds) {
                  pendingCancellationIds.add(cancelJobId)
                  scope.launch {
                    try {
                      val result=withContext(Dispatchers.IO){api("POST","/api/v1/jobs/$cancelJobId/cancel")}
                      val rows=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/jobs").decodeToString())}
                      jobs=(0 until rows.length()).map{rows.getJSONObject(it)}
                      status=result.optString("message").ifBlank{"Cancellation requested"}
                      actionError=""
                    } catch(e:Exception) {
                      if(e is CancellationException) throw e
                      status=e.message ?: "Cancellation request failed"
                      actionError=status
                      actionRecovery=(e as? StudioApiException)?.recoveryGuide ?: recoveryGuideFor(status)
                    } finally { pendingCancellationIds.remove(cancelJobId) }
                  }
                }
              }){Text(if(cancelPending) "Requesting cancellation…" else if(jobStatus=="queued") "Cancel job" else "Cancel current run")}
              if(cancelling) Text("Stopping this job. The status will change to Cancelled when the worker exits.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.primary)
              if(jobStatus=="interrupted") TextButton(onClick={submitWork{
                val check=api("POST","/api/v1/jobs/${job.optString("id")}/reconcile")
                actionError=check.optString("message")
                val a=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/jobs").decodeToString())}
                jobs=(0 until a.length()).map{a.getJSONObject(it)}
              }}){Text("Check PC worker")}
              if(jobStatus in listOf("failed","canceled") && job.optBoolean("retryAllowed",true)) TextButton(onClick={submitWork{val retry=api("POST","/api/v1/jobs/${job.optString("id")}/retry");val a=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/jobs").decodeToString())};jobs=(0 until a.length()).map{a.getJSONObject(it)};status=if(retry.optBoolean("deduplicated")) "Matching render already queued; kept one job" else "Retry queued"}}){Text("Retry")}
              else if(jobStatus in listOf("failed","canceled") && job.optString("retryBlockedReason").isNotBlank()) Text(job.optString("retryBlockedReason"),style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.error)
            }
          }
        }
      }
      2 -> LazyColumn(Modifier.fillMaxSize().padding(padding).padding(16.dp),verticalArrangement=Arrangement.spacedBy(12.dp)) {
        item {
          Text("Render Queue",style=MaterialTheme.typography.headlineSmall,fontWeight=FontWeight.Bold)
          Text("Prepare each clip, review its mask and reference, then add it here. Starting renders sends them to the PC’s single GPU worker in order. Tracking and Qwen also use that worker, so finish GPU preparation before starting a batch.",style=MaterialTheme.typography.bodyMedium)
          Text(if(serverState=="PC connected")"PC connected · standby queue refreshes every 5 seconds" else status,style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
        }
        item { Row(horizontalArrangement=Arrangement.spacedBy(8.dp)) {
          OutlinedButton(onClick={submitWork{val rows=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/render-standby").decodeToString())};standbyRenders=(0 until rows.length()).map{rows.getJSONObject(it)}}},enabled=!busy){Text("Refresh")}
          Button(onClick={submitWork{val response=api("POST","/api/v1/render-standby/start-all");val rows=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/render-standby").decodeToString())};standbyRenders=(0 until rows.length()).map{rows.getJSONObject(it)};val jobsJson=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/jobs").decodeToString())};jobs=(0 until jobsJson.length()).map{jobsJson.getJSONObject(it)};status="Started ${response.optInt("submitted")} ready render(s). The PC will process them sequentially."}},enabled=!busy&&standbyRenders.any{it.optString("status") in listOf("ready","failed")}){Text("Start all ready renders")}
        } }
        if(standbyRenders.isEmpty()) item { Card(Modifier.fillMaxWidth()){Column(Modifier.padding(16.dp)){Text("No renders waiting",fontWeight=FontWeight.SemiBold);Text("When a clip is fully prepared, choose Add to render queue on its Review step.",style=MaterialTheme.typography.bodySmall)}} }
        items(standbyRenders,key={it.optString("id")}) { item ->
          val id=item.optString("id");val state=item.optString("status");val jobState=item.optString("jobStatus")
          val canStart=state in listOf("ready","failed")
          Card(Modifier.fillMaxWidth()) { Column(Modifier.padding(14.dp),verticalArrangement=Arrangement.spacedBy(7.dp)) {
            Text(item.optString("projectName","SCAIL project"),fontWeight=FontWeight.Bold)
            Text(when(state){"submitted"->"Submitted · ${jobState.ifBlank{"waiting"}}";"ready"->"Ready to render";"stale"->"Needs project review";"failed"->"Could not start";else->state.replaceFirstChar{it.uppercase()}},color=if(state=="stale"||state=="failed")MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary,fontWeight=FontWeight.SemiBold)
            Text("${item.optInt("frames")} frames · source frames ${item.optInt("startFrame")+1}–${item.optInt("endFrame")+1} · seed ${item.optInt("seed",42017)}",style=MaterialTheme.typography.bodySmall)
            if(item.optString("faceModel").isNotBlank()) Text("FaceForge: ${item.optString("faceModel")} · ${item.optString("faceTargetMode").replace('_',' ')}${if(item.optBoolean("upscale"))" · then 2× upscale" else ""}",style=MaterialTheme.typography.bodySmall)
            if(item.optString("error").isNotBlank()) Text(item.optString("error"),style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.error)
            if(canStart) Row(horizontalArrangement=Arrangement.spacedBy(8.dp)) {
              Button(onClick={submitWork{val result=api("POST","/api/v1/render-standby/$id/start");val rows=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/render-standby").decodeToString())};standbyRenders=(0 until rows.length()).map{rows.getJSONObject(it)};val allJobs=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/jobs").decodeToString())};jobs=(0 until allJobs.length()).map{allJobs.getJSONObject(it)};status=if(result.optString("status")=="stale")result.optString("error") else "Render queued · ${result.optString("jobId").take(8)}"}},enabled=!busy){Text("Start this render")}
              TextButton(onClick={submitWork{api("DELETE","/api/v1/render-standby/$id");standbyRenders=standbyRenders.filterNot{it.optString("id")==id};status="Removed from render queue"}},enabled=!busy){Text("Remove")}
            }
            if(state=="stale") TextButton(onClick={submitWork{api("DELETE","/api/v1/render-standby/$id");standbyRenders=standbyRenders.filterNot{it.optString("id")==id};status="Removed stale render. Reopen the project, review current inputs, then add it again."}},enabled=!busy){Text("Remove stale render")}
          } }
        }
      }
      4 -> LazyColumn(Modifier.fillMaxSize().padding(padding).padding(16.dp),verticalArrangement=Arrangement.spacedBy(12.dp)) {
        item { Text("Results",style=MaterialTheme.typography.headlineSmall,fontWeight=FontWeight.Bold); Text("Raw renders stay separate from FaceForge and 2× upscales."); Text(if(serverState=="PC connected") "PC connected · results refresh every 5 seconds" else status) }
        if(results.isEmpty()) item { Card(Modifier.fillMaxWidth()){Text("Completed renders will appear here.",Modifier.padding(16.dp))} }
        items(results, key={it.optString("rawArtifactId").ifBlank{it.optString("projectId")}}) { item ->
          val id=item.getString("projectId")
          val rawPath=item.optString("raw")
          val facePath=item.optString("face")
          val upscaledPath=item.optString("upscaled")
          val rawArtifactId=item.optString("rawArtifactId")
          val rawCardKey=rawArtifactId.ifBlank{"$id|$rawPath"}
          val rawSha256=item.optString("rawSha256")
          val rawIntegrityOk=item.optBoolean("rawIntegrityOk",true)
          val requestedFaceModel=item.optString("requestedFaceModel").takeUnless{it=="null"}.orEmpty()
          val requestedSourceFace=item.optBoolean("requestedSourceFace",false)
          val allFemaleAuto=item.optString("requestedFaceTargetMode")=="all_female" && (requestedFaceModel.isNotBlank()||requestedSourceFace)
          val requestedUpscale=item.optBoolean("requestedUpscale",false)
          val savedScanId=item.optString("faceScanId").takeUnless{it=="null"}.orEmpty()
          val faceArtifactId=item.optString("faceArtifactId")
          val upscaledArtifactId=item.optString("upscaledArtifactId")
          val hasFace=facePath.isNotBlank() && facePath!="null"
          val hasUpscale=upscaledPath.isNotBlank() && upscaledPath!="null"
          var selectedVariant by rememberSaveable(rawCardKey) { mutableStateOf(if(hasUpscale)"upscaled" else if(hasFace)"face" else "raw") }
          LaunchedEffect(hasFace,hasUpscale,selectedVariant) {
            if((selectedVariant=="face" && !hasFace) || (selectedVariant=="upscaled" && !hasUpscale)) selectedVariant="raw"
          }
          val selectedPath=when(selectedVariant){"face"->facePath;"upscaled"->upscaledPath;else->rawPath}
          val selectedArtifactId=when(selectedVariant){"face"->faceArtifactId;"upscaled"->upscaledArtifactId;else->rawArtifactId}
          val selectedSha=when(selectedVariant){"face"->item.optString("faceSha256");"upscaled"->item.optString("upscaledSha256");else->rawSha256}.takeUnless{it=="null"}.orEmpty()
          val selectedIntegrityOk=when(selectedVariant){"face"->item.optBoolean("faceIntegrityOk",true);"upscaled"->item.optBoolean("upscaledIntegrityOk",true);else->item.optBoolean("rawIntegrityOk",true)}
          val selectedIntegrityMessage=when(selectedVariant){"face"->item.optString("faceIntegrityMessage");"upscaled"->item.optString("upscaledIntegrityMessage");else->item.optString("rawIntegrityMessage")}
          val faceCandidates=faceCandidatesByArtifact[rawCardKey].orEmpty()
          val scan=faceScansByArtifact[rawCardKey]
          val selectedTrack=selectedFaceTrackByArtifact[rawCardKey]
          val autoRequested=requestedFaceModel.isNotBlank()||requestedSourceFace
          val activeResultJob=jobs.firstOrNull { job ->
            job.optString("kind") in listOf("face_scan","finish") && job.optString("status") in listOf("queued","running","interrupted") &&
              runCatching { JSONObject(job.optString("settings","{}")).optString("_sourceArtifactId")==rawArtifactId }.getOrDefault(false)
          }
          // The selection shown during FaceForge must come from the immutable
          // queued job, not the editable card state. This also makes reconnects
          // show the target that the PC actually received.
          val submittedCandidateId=activeResultJob?.takeIf{it.optString("kind")=="finish"}
            ?.let{runCatching{JSONObject(it.optString("settings","{}")).optString("_candidateId")}.getOrNull()}
            ?.takeIf{it.isNotBlank()} ?: submittedFaceCandidateByArtifact[rawCardKey].orEmpty()
          val submittedCandidate=faceCandidates.firstOrNull{it.candidateId==submittedCandidateId}
          val displayedTrack=submittedCandidate?.slotId ?: selectedTrack
          LaunchedEffect(id,rawCardKey,savedScanId,allFemaleAuto,faceArtifactId,activeResultJob?.optString("id")) {
            if(shouldShowResultFaceControls(faceArtifactId,activeResultJob!=null,allFemaleAuto) && rawArtifactId.isNotBlank() && savedScanId.isNotBlank() && faceScansByArtifact[rawCardKey]?.optString("scanId")!=savedScanId) {
              try { loadFaceArtifactScan(id,rawCardKey,savedScanId) }
              catch(e:Exception) { resultMessages[rawCardKey]="Could not load detected faces: ${e.message?:"check the PC connection"}" }
            }
          }
          Card(Modifier.fillMaxWidth()) { Column(Modifier.padding(14.dp),verticalArrangement=Arrangement.spacedBy(8.dp)) {
            Text(item.optString("name"),fontWeight=FontWeight.Bold)
            if(activeResultJob!=null) Text("${if(activeResultJob.optString("kind")=="face_scan")"Face detection" else "Finishing"} · ${activeResultJob.optString("status")} · ${activeResultJob.optString("message")}",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.primary)
            if(!selectedIntegrityOk) Text(selectedIntegrityMessage.ifBlank{"This saved file was replaced by another run. This preview may be historical; playback and download are disabled."},style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.error)
            if(selectedIntegrityOk) ResultPreviewSection(id,endpoint,token,rawPath,facePath,upscaledPath,rawArtifactId,faceArtifactId,upscaledArtifactId,selectedVariant,{selectedVariant=it}) { frames,index,variant ->
              zoomFrames=frames;zoomFrameIndex=index;zoomFrameVariant=variant;zoomBitmap=frames[index].second
              zoomTitle="${variant.replaceFirstChar{it.uppercase()}} · ${"%.2f".format(frames[index].first)} s"
            }
            Text("Saved in My Videos · "+rawPath.replace('\\','/').substringBeforeLast('/').substringAfterLast('/'),style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
            Row(Modifier.fillMaxWidth(),horizontalArrangement=Arrangement.spacedBy(6.dp)) {
              Button(onClick={submitResultWork(rawCardKey) {
                val file=downloadResult(id,rawCardKey,selectedVariant,selectedPath,selectedArtifactId,selectedSha)
                val uri=androidx.core.content.FileProvider.getUriForFile(context,"${context.packageName}.provider",file)
                context.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri,"video/mp4").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION));resultMessages[rawCardKey]="Opened selected video"
              }},enabled=resultBusy[rawCardKey]!=true&&selectedIntegrityOk,modifier=Modifier.weight(1f)){Text("Play")}
              OutlinedButton(onClick={
                val pending=JSONObject().put("project",id).put("cardKey",rawCardKey).put("kind",selectedVariant).put("path",selectedPath).put("artifactId",selectedArtifactId).put("sha256",selectedSha)
                prefs.edit().putString("pendingVideoSave",pending.toString()).apply()
                saveVideo.launch(selectedPath.replace('\\','/').substringAfterLast('/').ifBlank { "SCAIL video.mp4" })
              },enabled=resultBusy[rawCardKey]!=true&&selectedIntegrityOk,modifier=Modifier.weight(1f)){Text("Save")}
              OutlinedButton(onClick={submitResultWork(rawCardKey) {
                val file=downloadResult(id,rawCardKey,selectedVariant,selectedPath,selectedArtifactId,selectedSha)
                val uri=androidx.core.content.FileProvider.getUriForFile(context,"${context.packageName}.provider",file)
                val share=Intent(Intent.ACTION_SEND).setType("video/mp4").putExtra(Intent.EXTRA_STREAM,uri).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                context.startActivity(Intent.createChooser(share,"Share video"));resultMessages[rawCardKey]="Choose where to share the selected video."
              }},enabled=resultBusy[rawCardKey]!=true&&selectedIntegrityOk,modifier=Modifier.weight(1f)){Text("Share")}
            }
            if(upscaledPath.isNotBlank()&&upscaledPath!="null") Text(if(item.optBoolean("upscaledFromFace",false))"2× input: FaceForge video" else "2× input: raw video",style=MaterialTheme.typography.bodySmall)
            if(autoRequested && allFemaleAuto && faceArtifactId.isBlank()) Text("All-female FaceForge is applying the selected model to every detected female face. No individual face selection is needed.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.primary)
            if(autoRequested && !allFemaleAuto && faceArtifactId.isBlank() && faceCandidates.isEmpty()) Text("Face detection runs on the PC. If the person is not clear, choose a face here; for older renders, tap Detect faces.",style=MaterialTheme.typography.bodySmall)
            if(autoRequested) Text("Selected FaceForge identity: ${if(requestedSourceFace)"reference photo" else requestedFaceModel}",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
            if(autoRequested && faceArtifactId.isBlank()) Text(if(requestedUpscale)"Planned finishing: FaceForge and 2× upscale" else "Planned finishing: FaceForge without upscaling",style=MaterialTheme.typography.bodySmall)
            if(shouldShowResultFaceControls(faceArtifactId,activeResultJob!=null,allFemaleAuto)) {
            val resultFaceChoice=resultFaceChoiceByArtifact[rawCardKey]
              ?: prefs.getString("resultFaceChoice:$rawCardKey",null)
              ?: if(requestedSourceFace) "Use reference photo’s face" else requestedFaceModel.ifBlank { "Off" }
            CacheMenu(resultFaceChoice,listOf("Off","Use reference photo’s face",*faceModels.toTypedArray()),"FaceForge identity for this result",enabled=activeResultJob==null&&rawIntegrityOk) {
              resultFaceChoiceByArtifact[rawCardKey]=it
              prefs.edit().putString("resultFaceChoice:$rawCardKey",it).apply()
            }
            if(rawIntegrityOk) FaceIdentityPreview(endpoint,token,resultFaceChoice,rawArtifactId,null) { bitmap,title->zoomFrames=emptyList();zoomBitmap=bitmap;zoomTitle=title }
            Button(onClick={submitResultWork(rawCardKey) {
              val found=scanFaceArtifact(id,rawArtifactId,rawSha256)
              item.put("faceScanId",found.optString("scanId"));results=results.toList()
              resultMessages[rawCardKey]="Found ${faceCandidatesByArtifact[rawCardKey].orEmpty().size} face candidates for this exact render. Inspect the thumbnails and choose the person."
            }},enabled=resultBusy[rawCardKey]!=true && activeResultJob==null && rawIntegrityOk && rawPath.isNotBlank()){Text(if(faceCandidates.isEmpty())"Detect faces in this render" else "Rescan faces in this render")}
            if(faceCandidates.isNotEmpty()) {
              val targetLabel=when {
                submittedCandidate!=null -> "FaceForge is locked to Face ${submittedCandidate.slotId+1} · frame ${submittedCandidate.frameNumber+1} for this job"
                activeResultJob?.optString("kind")=="finish" -> "FaceForge target submitted · restoring its exact face selection…"
                activeResultJob!=null -> "Face selection is locked while this operation runs"
                else -> "Choose the detected face to change"
              }
              Text(targetLabel,fontWeight=FontWeight.SemiBold)
              faceCandidates.forEach { candidate ->
                val selectionLocked=activeResultJob!=null || resultBusy[rawCardKey]==true
                Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).clickable(enabled=!selectionLocked){selectedFaceTrackByArtifact[rawCardKey]=candidate.slotId;submittedFaceCandidateByArtifact.remove(rawCardKey)}.padding(8.dp),verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(10.dp)) {
                  RadioButton(selected=displayedTrack==candidate.slotId,enabled=!selectionLocked,onClick={selectedFaceTrackByArtifact[rawCardKey]=candidate.slotId;submittedFaceCandidateByArtifact.remove(rawCardKey)})
                  Image(candidate.bitmap.asImageBitmap(),"Detected face ${candidate.slotId+1}",Modifier.size(64.dp).clip(RoundedCornerShape(8.dp)),contentScale=ContentScale.Crop)
                  Column { Text("Face ${candidate.slotId+1} · frame ${candidate.frameNumber+1}",fontWeight=FontWeight.Medium);Text("${"%.2f".format(candidate.timestampSeconds)} s · ${(candidate.confidence*100).toInt()}% confidence",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant) }
                }
              }
            }
            val targetFaceModel=resultFaceChoice.takeIf{it!="Off" && it!="Use reference photo’s face"}
            val targetSourceFace=resultFaceChoice=="Use reference photo’s face"
            val needsFaceTrack=targetFaceModel!=null||targetSourceFace
            val canFinish=if(needsFaceTrack) scan!=null&&selectedTrack!=null else true
            if(needsFaceTrack && faceArtifactId.isBlank()) {
              Button(onClick={
                val slot=selectedTrack ?: return@Button
                val candidate=faceCandidates.firstOrNull{it.slotId==slot} ?: return@Button
                val scanId=scan?.optString("scanId").orEmpty()
                val model=targetFaceModel;val useSource=targetSourceFace
                submittedFaceCandidateByArtifact[rawCardKey]=candidate.candidateId
                submitResultWork(rawCardKey) { applyFaceToArtifact(id,rawArtifactId,rawSha256,scanId,slot,model,useSource,false,candidateId=candidate.candidateId) }
              },enabled=resultBusy[rawCardKey]!=true&&activeResultJob==null&&rawIntegrityOk&&canFinish){Text("Apply FaceForge to selected face")}
              OutlinedButton(onClick={
                val slot=selectedTrack ?: return@OutlinedButton
                val candidate=faceCandidates.firstOrNull{it.slotId==slot} ?: return@OutlinedButton
                val scanId=scan?.optString("scanId").orEmpty()
                val model=targetFaceModel;val useSource=targetSourceFace
                submittedFaceCandidateByArtifact[rawCardKey]=candidate.candidateId
                submitResultWork(rawCardKey) { applyFaceToArtifact(id,rawArtifactId,rawSha256,scanId,slot,model,useSource,true,candidateId=candidate.candidateId) }
              },enabled=resultBusy[rawCardKey]!=true&&activeResultJob==null&&rawIntegrityOk&&canFinish){Text("Apply FaceForge, then upscale 2×")}
            }
            }
            OutlinedButton(onClick={submitResultWork(rawCardKey) {
              applyFaceToArtifact(id,rawArtifactId,rawSha256,"",0,null,false,true)
            }},enabled=resultBusy[rawCardKey]!=true&&activeResultJob==null&&rawIntegrityOk){Text("Upscale raw video 2×")}
            if(faceArtifactId.isNotBlank()) OutlinedButton(onClick={submitResultWork(rawCardKey) {
              applyFaceToArtifact(id,rawArtifactId,rawSha256,"",0,null,false,true,faceArtifactId)
            }},enabled=resultBusy[rawCardKey]!=true&&activeResultJob==null){Text("Upscale FaceForge video 2×")}
            OutlinedButton(onClick={submitWork { val file=File(context.getExternalFilesDir(null),"${id}_SPEC.txt");withContext(Dispatchers.IO){StudioApi.download(endpoint,token,"/api/v1/projects/$id/result/spec",file){n,_->scope.launch { downloadStatus="Downloading spec · ${n} bytes" }}};status="SPEC.txt saved: ${file.name}" }},enabled=!busy){Text("Download spec sheet")}
            val resultMessage=resultMessages[rawCardKey]
            Text(resultMessage ?: if(serverState=="PC connected")"PC connected" else status)
            if(resultMessage!=null && (resultMessage.startsWith("Could not",true) || resultMessage.contains("failed",true) || resultMessage.contains("HTTP ",true))) {
              TextButton(onClick={recoveryDialog=resultRecoveryByArtifact[rawCardKey] ?: recoveryGuideFor(resultMessage)}){Text("How to fix this result error")}
            }
          } }
        }
      }
      else -> LazyColumn(Modifier.fillMaxSize().padding(padding).padding(16.dp),verticalArrangement=Arrangement.spacedBy(12.dp)) {
        item {
          Text("Clip catalog",style=MaterialTheme.typography.headlineSmall,fontWeight=FontWeight.Bold)
          Text("Keep reviewed clips and masks ready. Choose a catalog clip to start a fresh project, then prepare a new reference.",style=MaterialTheme.typography.bodyMedium)
          Text("Source videos are stored encrypted on the PC. Mask files and generated previews are separate derived assets.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
          Text(if(serverState=="PC connected")"PC connected · catalog syncs automatically" else "PC reconnecting · saved clips remain on this device screen",style=MaterialTheme.typography.labelSmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
        }
        item {
          Card(Modifier.fillMaxWidth(),shape=RoundedCornerShape(20.dp)) { Column(Modifier.padding(16.dp),verticalArrangement=Arrangement.spacedBy(10.dp)) {
            Text("Save this reviewed clip",fontWeight=FontWeight.SemiBold,style=MaterialTheme.typography.titleMedium)
            Text(if(maskAttachmentSha.isNotBlank())"Current video and attached mask are ready to save." else "Build, review and attach a mask in Create before saving a clip.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
            Button(onClick={submitWork {
              val body=JSONObject().put("projectId",projectId).put("name",projectName).put("mediaRevision",currentMediaRevision).put("videoRevision",maskAttachmentVideoRevision)
                .put("maskSha256",maskAttachmentMaskSha).put("attachmentSha256",maskAttachmentSha).put("startFrame",maskAttachmentStartFrame).put("endFrame",maskAttachmentEndFrame)
              api("POST","/api/v1/clip-catalog",body)
              val rows=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET","/api/v1/clip-catalog").decodeToString())}
              clipCatalogItems=(0 until rows.length()).map{rows.getJSONObject(it)};status="Saved ${projectName} with its reviewed mask in Clip catalog"
            }},enabled=!busy && clipCatalogSupported && projectId.isNotBlank() && maskAttachmentSha.isNotBlank() && maskAttachmentVideoRevision==currentVideoRevision && maskAttachmentMaskSha==approvedMaskSha,modifier=Modifier.fillMaxWidth(),shape=RoundedCornerShape(14.dp)){Text("Save current clip and mask")}
          } }
        }
        item {
          Row(horizontalArrangement=Arrangement.spacedBy(8.dp),verticalAlignment=Alignment.CenterVertically) {
            OutlinedTextField(value=catalogSearch,onValueChange={catalogSearch=it},modifier=Modifier.weight(1f),singleLine=true,label={Text("Find a clip")},shape=RoundedCornerShape(14.dp))
            FilterChip(selected=catalogFavoritesOnly,onClick={catalogFavoritesOnly=!catalogFavoritesOnly;submitWork { val route=if(catalogFavoritesOnly)"/api/v1/clip-catalog?favoritesOnly=true" else "/api/v1/clip-catalog";val rows=withContext(Dispatchers.IO){JSONArray(StudioApi.request(endpoint,token,"GET",route).decodeToString())};clipCatalogItems=(0 until rows.length()).map{rows.getJSONObject(it)} }},label={Text("Favorites")},modifier=Modifier.heightIn(min=44.dp))
          }
        }
        val visibleCatalog=clipCatalogItems.filter { item ->
          val query=catalogSearch.trim().lowercase()
          query.isBlank() || item.optString("name").lowercase().contains(query) || item.optJSONArray("tags")?.let { tags -> (0 until tags.length()).any { tags.optString(it).lowercase().contains(query) } }==true
        }
        if(!clipCatalogSupported) item { Card(Modifier.fillMaxWidth()){Text("Update the PC companion to enable the clip catalog.",Modifier.padding(16.dp),color=MaterialTheme.colorScheme.error)} }
        else if(!catalogLoaded && catalogError.isBlank()) item { Card(Modifier.fillMaxWidth(),shape=RoundedCornerShape(20.dp)){Row(Modifier.padding(16.dp),horizontalArrangement=Arrangement.spacedBy(12.dp),verticalAlignment=Alignment.CenterVertically){CircularProgressIndicator(Modifier.size(22.dp),strokeWidth=2.dp);Text("Loading saved clips…")}} }
        else if(catalogError.isNotBlank()) item { Card(Modifier.fillMaxWidth(),shape=RoundedCornerShape(20.dp)){Column(Modifier.padding(16.dp),verticalArrangement=Arrangement.spacedBy(8.dp)){Text("Catalog unavailable",fontWeight=FontWeight.SemiBold,color=MaterialTheme.colorScheme.error);Text(catalogError,style=MaterialTheme.typography.bodySmall);OutlinedButton(onClick={catalogLoaded=false;catalogError="";connectionRefresh++},modifier=Modifier.heightIn(min=44.dp)){Text("Retry")}}} }
        else if(visibleCatalog.isEmpty()) item { Card(Modifier.fillMaxWidth(),shape=RoundedCornerShape(20.dp)){Column(Modifier.padding(16.dp),verticalArrangement=Arrangement.spacedBy(6.dp)){Text(if(catalogFavoritesOnly)"No favorite clips yet" else "Your reusable clips will appear here",fontWeight=FontWeight.SemiBold);Text(if(catalogFavoritesOnly)"Tap the star on any saved clip to favorite it." else "Save a reviewed mask once. Later, load that clip and pair it with a different reference without tracking again.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)}} }
        items(visibleCatalog,key={it.optString("id")}) { item ->
          val itemId=item.optString("id");var preview by remember(itemId){mutableStateOf<android.graphics.Bitmap?>(null)}
          LaunchedEffect(itemId,endpoint,token) {
            val bytes=runCatching { withContext(Dispatchers.IO){cachedProjectAsset("clip-catalog", "clip-catalog-preview:$itemId", "/api/v1/clip-catalog/$itemId/preview")} }.getOrNull()
            preview=bytes?.let { decodeStudioImage(it) }
          }
          Card(Modifier.fillMaxWidth(),shape=RoundedCornerShape(20.dp),border=androidx.compose.foundation.BorderStroke(1.dp,MaterialTheme.colorScheme.outlineVariant)) {
            Column(Modifier.padding(14.dp),verticalArrangement=Arrangement.spacedBy(9.dp)) {
              Row(verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(12.dp)) {
                if(preview!=null) Image(preview!!.asImageBitmap(),contentDescription="First frame of ${item.optString("name")}",modifier=Modifier.size(width=112.dp,height=72.dp).clip(RoundedCornerShape(12.dp)),contentScale=ContentScale.Crop)
                else Box(Modifier.size(width=112.dp,height=72.dp).clip(RoundedCornerShape(12.dp)).background(MaterialTheme.colorScheme.surfaceVariant),contentAlignment=Alignment.Center){Text("VIDEO",style=MaterialTheme.typography.labelSmall,color=MaterialTheme.colorScheme.onSurfaceVariant)}
                Column(Modifier.weight(1f),verticalArrangement=Arrangement.spacedBy(3.dp)) {
                  Text(item.optString("name","Saved clip"),fontWeight=FontWeight.SemiBold,style=MaterialTheme.typography.titleSmall)
                  Text("${item.optInt("selectedFrames")} frames · ${"%.1f".format(item.optDouble("durationSeconds"))}s · ${item.optInt("width")}×${item.optInt("height")}",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
                }
              FilterChip(selected=item.optBoolean("favorite"),onClick={submitWork { val updated=api("PATCH","/api/v1/clip-catalog/$itemId",JSONObject().put("favorite",!item.optBoolean("favorite")));clipCatalogItems=if(catalogFavoritesOnly&&!updated.optBoolean("favorite"))clipCatalogItems.filterNot{it.optString("id")==itemId}else clipCatalogItems.map{if(it.optString("id")==itemId)updated else it} }},enabled=!busy,label={Text("Favorite")},modifier=Modifier.heightIn(min=44.dp))
              }
              Text(if(item.optBoolean("ready"))"${item.optString("status","Ready for a reference")}" else "Needs attention · ${item.optString("status","Source or mask needs repair")}",style=MaterialTheme.typography.labelLarge,color=if(item.optBoolean("ready"))MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error)
              Text("Mask reviewed · ${item.optInt("correctionCount")} correction anchors · source frame ${item.optInt("startFrame")+1}–${item.optInt("endFrame")+1}",style=MaterialTheme.typography.bodySmall)
              Row(horizontalArrangement=Arrangement.spacedBy(8.dp),verticalAlignment=Alignment.CenterVertically) {
                Button(onClick={submitWork {
                  val body=JSONObject().put("name",item.optString("name")).put("referenceProjectId",projectId.takeIf{it.isNotBlank()}?:JSONObject.NULL)
                  val result=api("POST","/api/v1/clip-catalog/$itemId/use",body)
                  val newId=result.getString("projectId");val revision=result.getString("videoRevision");val digest=result.getString("maskSha256")
                  val start=result.optInt("startFrame");val end=result.optInt("endFrame")
                  val draft=JSONObject().put("clip","trim").put("face","").put("faceModel",faceChoice).put("faceTargetMode",faceTargetMode).put("finish","")
                    .put("mask",digest).put("maskAttachment",result.getString("attachmentSha256")).put("maskAttachmentVideoRevision",revision).put("maskAttachmentMaskSha",digest)
                    .put("maskAttachmentStartFrame",start).put("maskAttachmentEndFrame",end).put("qwenRequested",true).put("referenceRouteDirty",false)
                  prefs.edit().putString("projectId",newId).putInt("trimStartFrame",start).putInt("trimEndFrame",end).putInt("currentFrame",start)
                    .putString(setupDraftKey(newId,revision),draft.toString()).apply()
                  projectName=item.optString("name","Catalog clip");projectId=newId;wizardStep=2;tab=0;connectionRefresh++
                  status=if(result.optBoolean("referenceReady"))"Catalog clip loaded with its reviewed mask. Choose the clip range, then prepare the current reference." else "Catalog clip loaded. Choose a reference photo to continue."
                }},enabled=!busy && item.optBoolean("ready"),modifier=Modifier.weight(1f),shape=RoundedCornerShape(14.dp)){Text("Use with current reference")}
                TextButton(onClick={submitWork { api("DELETE","/api/v1/clip-catalog/$itemId");clipCatalogItems=clipCatalogItems.filterNot{it.optString("id")==itemId};status="Removed ${item.optString("name")} from Clip catalog" }},enabled=!busy,modifier=Modifier.heightIn(min=44.dp)){Text("Remove")}
              }
            }
          }
        }
      }
    }
  }
  RecoveryGuideDialog(recoveryDialog){recoveryDialog=null}
  if(showJobProgressDetails) AlertDialog(
    onDismissRequest={showJobProgressDetails=false},
    title={Text(when(currentJobKind){"track"->"Building person mask";"mask_preview"->"Checking one frame";"qwen"->"Preparing Qwen reference";"render"->"Rendering replacement";"finish"->"Finishing video";else->"Starting your job"})},
    text={Column(verticalArrangement=Arrangement.spacedBy(9.dp)){
      Text(if(activeJob.isBlank() && busy)status else currentJobMessage,style=MaterialTheme.typography.bodyMedium)
      if(activeJobInfo!=null){
        LinearProgressIndicator(progress={currentJobProgress},modifier=Modifier.fillMaxWidth())
        Text("Worker-reported pipeline estimate · ${(currentJobProgress*100).roundToInt()}%",style=MaterialTheme.typography.labelMedium)
      } else Text("Sending your saved Include/Exclude points to the PC worker…",style=MaterialTheme.typography.bodySmall)
      currentFrameProgress?.let{Text(if(it.action.endsWith("step")) "${it.action}: ${it.current} of ${it.total}" else "${it.action}: frame ${it.current} of ${it.total}",fontWeight=FontWeight.SemiBold)}
      Text("Elapsed: ${formatElapsed(progressElapsedSeconds)}")
      val eta=activeJobRemainingSeconds
      val workerHasStepEta=currentJobMessage.contains("remaining",ignoreCase=true) &&
        (currentJobMessage.contains("step",ignoreCase=true) || currentJobMessage.contains("window",ignoreCase=true))
      when {
        eta!=null && !measuredEtaIsFresh(activeJobLastProgressAtMs,progressClockMs) -> Text("ETA paused until fresh PC progress arrives.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
        workerHasStepEta -> Text("Using the worker's live step-based estimate shown above.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
        eta!=null -> Text("Estimated remaining in this stage: about ${formatElapsed(eta.toDouble())} · measured from recent progress")
        else -> Text("Remaining time is calibrating from live progress.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
      }
      if(activeJob.isNotBlank()) {
        if(progressUpdateAgeSeconds<45) {
          Text(if(currentJobMessage.startsWith("Still working"))"Worker heartbeat received · still in this stage; waiting for the next frame/progress update." else "PC worker update ${progressUpdateAgeSeconds.roundToInt()}s ago · the job is running on your PC.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.primary)
        } else Text("No fresh PC update for ${formatElapsed(progressUpdateAgeSeconds)}. Reconnect to refresh the worker status.",style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.error)
      }
      Text("You can leave this screen; the PC keeps the job running.",style=MaterialTheme.typography.bodySmall)
    }},
    confirmButton={TextButton(onClick={showJobProgressDetails=false}){Text("Close")}},
    dismissButton={if(activeJob.isNotBlank())TextButton(onClick={showJobProgressDetails=false;tab=1}){Text("Open Jobs")}}
  )
  if(showConnection) AlertDialog(
    onDismissRequest={showConnection=false},title={Text("PC connection")},
    text={Column(verticalArrangement=Arrangement.spacedBy(8.dp)){
      Text("On the PC, run install.bat in the SCAIL Studio folder. Copy the Mobile companion URL and pairing token path it prints. For Tailscale, use the HTTPS URL; on the same Wi-Fi, use a local Wi-Fi URL.")
      OutlinedTextField(endpoint,{endpoint=it},label={Text("Mobile companion URL from PC setup")},singleLine=true)
      OutlinedTextField(token,{token=it},label={Text("Pairing token")},singleLine=true)
      Text("Background connection: ${prefs.getString("backgroundConnectionState","stopped")}. SCAIL keeps a visible Android notification and retries while minimized.",style=MaterialTheme.typography.bodySmall)
      if(companionRestartMessage.isNotBlank()) Text(companionRestartMessage,style=MaterialTheme.typography.bodySmall,color=if(companionRestarting) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error)
      OutlinedButton(enabled=!companionRestarting && endpoint.isNotBlank() && token.isNotBlank() && activeJob.isBlank(),onClick={
        companionRestarting=true;companionRestartMessage="Checking that the PC is idle…"
        scope.launch {
          try {
            val response=withContext(Dispatchers.IO){StudioApi.json(endpoint,token,"POST","/api/v1/control/restart",null)}
            companionRestartMessage=response.optString("message","Restart requested")
            prefs.edit().putString("backgroundConnectionState","reconnecting").putLong("backgroundConnectionCheckedAt",System.currentTimeMillis()).apply()
            BackgroundSyncService.startConnectionWatch(context)
            serverState="PC companion restarting…"
            showConnection=false
          } catch(e:Exception) {
            companionRestartMessage=e.message?.take(220) ?: "Restart failed; the companion is still running."
          } finally { companionRestarting=false }
        }
      }) { if(companionRestarting) CircularProgressIndicator(Modifier.size(16.dp),strokeWidth=2.dp) else Text("Restart PC companion") }
      TextButton(onClick={val launch=context.packageManager.getLaunchIntentForPackage("com.tailscale.ipn");if(launch!=null)context.startActivity(launch)else status="Install or open Tailscale, then reconnect."}){Text("Open Tailscale")}
      if(prefs.getBoolean("backgroundConnectionEnabled",false)) TextButton(onClick={BackgroundSyncService.stopConnectionWatch(context);serverState="Background connection stopped"}){Text("Stop background connection")}
    }},
    confirmButton={TextButton(onClick={
      prefs.edit().putString("endpoint",endpoint).putString("tokenCipher",TokenVault.encrypt(token)).remove("token").putString("backgroundConnectionState","checking").apply()
      requestNotificationPermissionForWork()
      BackgroundSyncService.startConnectionWatch(context)
      showConnection=false;serverState="Checking…";connectionRefresh++
    }){Text("Save and connect")}},
    dismissButton={TextButton(onClick={showConnection=false}){Text("Cancel")}}
  )
  if(zoomBitmap!=null) Dialog(onDismissRequest={zoomBitmap=null;zoomFrames=emptyList()},properties=androidx.compose.ui.window.DialogProperties(usePlatformDefaultWidth=false)){ZoomableImage(zoomBitmap!!,zoomTitle,{zoomBitmap=null;zoomFrames=emptyList()},position=if(zoomFrames.isNotEmpty())"${zoomFrameIndex+1} / ${zoomFrames.size}" else null,onPrevious=if(zoomFrames.isNotEmpty()&&zoomFrameIndex>0){{zoomFrameIndex--;zoomBitmap=zoomFrames[zoomFrameIndex].second;zoomTitle="${zoomFrameVariant.replaceFirstChar{it.uppercase()}} · ${"%.2f".format(zoomFrames[zoomFrameIndex].first)} s"}} else null,onNext=if(zoomFrames.isNotEmpty()&&zoomFrameIndex<zoomFrames.lastIndex){{zoomFrameIndex++;zoomBitmap=zoomFrames[zoomFrameIndex].second;zoomTitle="${zoomFrameVariant.replaceFirstChar{it.uppercase()}} · ${"%.2f".format(zoomFrames[zoomFrameIndex].first)} s"}} else null)}
}

@Composable
private fun StatusLine(text: String, busy: Boolean, progress: Float) {
  Card(Modifier.fillMaxWidth(),colors=CardDefaults.cardColors(containerColor=MaterialTheme.colorScheme.surfaceContainerHigh)){Column(Modifier.padding(12.dp),verticalArrangement=Arrangement.spacedBy(6.dp)){Row(verticalAlignment=Alignment.CenterVertically){if(busy) CircularProgressIndicator(Modifier.size(16.dp),strokeWidth=2.dp);Text(text,Modifier.padding(start=8.dp),style=MaterialTheme.typography.bodyMedium)};if(busy) LinearProgressIndicator(progress={progress.coerceIn(0f,1f)},modifier=Modifier.fillMaxWidth())}}
}

@Composable
private fun CompactJobProgressChip(currentJobTitle:String,subtitle:String,progress:Float,showReportedProgress:Boolean,onClick:()->Unit) {
  val fraction=progress.coerceIn(0f,1f)
  val progressText=if(showReportedProgress)"${(fraction*100).roundToInt()}% est." else "Starting"
  Surface(
    modifier=Modifier.widthIn(max=190.dp).semantics {
      contentDescription="$currentJobTitle, $subtitle, $progressText. Tap for details."
      stateDescription=progressText
      if(showReportedProgress) progressBarRangeInfo=ProgressBarRangeInfo(fraction,0f..1f)
    }.clickable(role=Role.Button,onClick=onClick),
    shape=RoundedCornerShape(18.dp),
    color=MaterialTheme.colorScheme.secondaryContainer,
    shadowElevation=6.dp
  ) {
    Row(Modifier.padding(horizontal=11.dp,vertical=8.dp),verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(8.dp)) {
      Box(Modifier.size(25.dp),contentAlignment=Alignment.Center) {
        CircularProgressIndicator(progress={fraction},modifier=Modifier.fillMaxSize(),strokeWidth=2.5.dp)
        Text(if(showReportedProgress)"${(fraction*100).roundToInt()}" else "…",fontSize=8.sp,fontWeight=FontWeight.Bold)
      }
      Column(Modifier.widthIn(max=132.dp)) {
        Text("$currentJobTitle · $progressText",style=MaterialTheme.typography.labelMedium,maxLines=1)
        Text(subtitle,style=MaterialTheme.typography.labelSmall,maxLines=1,color=MaterialTheme.colorScheme.onSecondaryContainer)
      }
    }
  }
}

@Composable
private fun TapPreview(bitmap: android.graphics.Bitmap, mask: android.graphics.Bitmap?, points: SnapshotStateList<TapPoint>, frame: Int, onTap: (Float,Float)->Unit) {
  var zoom by remember(frame) { mutableFloatStateOf(1f) }
  var panX by remember(frame) { mutableFloatStateOf(0f) }
  var panY by remember(frame) { mutableFloatStateOf(0f) }
  BoxWithConstraints(Modifier.fillMaxWidth().aspectRatio(bitmap.width.toFloat()/bitmap.height).clip(RoundedCornerShape(14.dp)).background(Color.Black)) {
    val canvasWidth=maxWidth; val canvasHeight=maxHeight
    val canvasWidthPx=constraints.maxWidth.toFloat(); val canvasHeightPx=constraints.maxHeight.toFloat()
    val state=rememberTransformableState { zoomChange,panChange,_ ->
      val next=(zoom*zoomChange).coerceIn(1f,4f)
      zoom=next
      if(next<=1f){panX=0f;panY=0f}else{
        val limitX=canvasWidthPx*(next-1f)/2f; val limitY=canvasHeightPx*(next-1f)/2f
        panX=(panX+panChange.x).coerceIn(-limitX,limitX);panY=(panY+panChange.y).coerceIn(-limitY,limitY)
      }
    }
    val wPx=canvasWidthPx; val hPx=canvasHeightPx
    Box(Modifier.fillMaxSize().graphicsLayer(scaleX=zoom,scaleY=zoom,translationX=panX,translationY=panY)) {
      Image(bitmap.asImageBitmap(),null,Modifier.fillMaxSize(),contentScale=ContentScale.FillBounds)
      if(mask!=null) Image(mask.asImageBitmap(),null,Modifier.fillMaxSize().graphicsLayer(alpha=.5f),contentScale=ContentScale.FillBounds)
      points.filter{it.frame==frame}.forEach{p -> Box(Modifier.offset(x=canvasWidth*p.x-11.dp,y=canvasHeight*p.y-11.dp).size(22.dp).clip(CircleShape).background(if(p.include) Color(0xCC00C853) else Color(0xCCF44336)).border(2.dp,Color.White,CircleShape),contentAlignment=Alignment.Center){Text(if(p.include) "+" else "−",color=Color.White,fontSize=13.sp,fontWeight=FontWeight.Bold)} }
    }
    Box(Modifier.fillMaxSize().pointerInput(frame,bitmap.width,bitmap.height,zoom,panX,panY){detectTapGestures(onDoubleTap={zoom=1f;panX=0f;panY=0f}){tap -> val x=((tap.x-wPx/2-panX)/zoom+wPx/2)/wPx;val y=((tap.y-hPx/2-panY)/zoom+hPx/2)/hPx;if(x in 0f..1f&&y in 0f..1f)onTap(x,y)}}.transformable(state))
    Text("Pinch to zoom · drag to pan · double tap to reset",Modifier.align(Alignment.BottomCenter).padding(8.dp).clip(RoundedCornerShape(8.dp)).background(Color(0xAA000000)).padding(horizontal=10.dp,vertical=5.dp),color=Color.White,fontSize=11.sp)
  }
}

@Composable
private fun ZoomableImage(bitmap: android.graphics.Bitmap, title: String, onClose: () -> Unit, position:String?=null, onPrevious:(()->Unit)?=null, onNext:(()->Unit)?=null) {
  var scale by remember(title) { mutableFloatStateOf(1f) }
  var pan by remember(title) { mutableStateOf(androidx.compose.ui.geometry.Offset.Zero) }
  val transform=rememberTransformableState { zoom,delta,_ -> scale=(scale*zoom).coerceIn(1f,8f);pan=if(scale<=1f) androidx.compose.ui.geometry.Offset.Zero else pan+delta }
  Column(Modifier.fillMaxSize().background(Color.Black).padding(10.dp),verticalArrangement=Arrangement.spacedBy(8.dp)) {
    Row(verticalAlignment=Alignment.CenterVertically){Text(title,color=Color.White,modifier=Modifier.weight(1f),fontWeight=FontWeight.SemiBold);TextButton(onClick=onClose){Text("Close")}}
    Row(horizontalArrangement=Arrangement.spacedBy(8.dp),verticalAlignment=Alignment.CenterVertically){OutlinedButton(onClick={scale=(scale/1.5f).coerceAtLeast(1f);if(scale==1f)pan=androidx.compose.ui.geometry.Offset.Zero}){Text("−")};Text("${(scale*100).toInt()}%",color=Color.White);OutlinedButton(onClick={scale=(scale*1.5f).coerceAtMost(8f)}){Text("+")};TextButton(onClick={scale=1f;pan=androidx.compose.ui.geometry.Offset.Zero}){Text("Fit")}}
    if(position!=null) Row(Modifier.fillMaxWidth(),horizontalArrangement=Arrangement.SpaceBetween,verticalAlignment=Alignment.CenterVertically){TextButton(onClick={onPrevious?.invoke()},enabled=onPrevious!=null){Text("‹ Previous")};Text(position,color=Color.White);TextButton(onClick={onNext?.invoke()},enabled=onNext!=null){Text("Next ›")}}
    Box(Modifier.weight(1f).fillMaxWidth().transformable(transform).pointerInput(title){detectTapGestures(onDoubleTap={scale=if(scale>1f)1f else 2f;pan=androidx.compose.ui.geometry.Offset.Zero})},contentAlignment=Alignment.Center){Image(bitmap.asImageBitmap(),null,Modifier.fillMaxSize().graphicsLayer(scaleX=scale,scaleY=scale,translationX=pan.x,translationY=pan.y),contentScale=ContentScale.Fit)}
    Text("Pinch to zoom · drag to pan · double tap to zoom",color=Color.LightGray,style=MaterialTheme.typography.bodySmall)
  }
}

private class CachedResultPreview {
  var frames by mutableStateOf(emptyList<Pair<Double,android.graphics.Bitmap>>())
  var message by mutableStateOf("Preview not loaded")
  var details by mutableStateOf("")
  var loading by mutableStateOf(false)
  var attempted by mutableStateOf(false)
}

/** Retain immutable-output thumbnails across five-second Results list refreshes and tab changes. */
private object ResultPreviewCache {
  private const val MAX_ENTRIES = 12
  private val entries = LinkedHashMap<String,CachedResultPreview>(16,0.75f,true)

  @Synchronized fun get(key:String):CachedResultPreview {
    entries[key]?.let{return it}
    val entry=CachedResultPreview()
    entries[key]=entry
    while(entries.size>MAX_ENTRIES) entries.remove(entries.keys.first())
    return entry
  }

  @Synchronized fun begin(entry:CachedResultPreview,force:Boolean):Boolean {
    if(entry.loading || (entry.attempted && !force)) return false
    entry.loading=true
    entry.attempted=true
    entry.frames=emptyList()
    entry.details=""
    entry.message="Preparing source and rendered first frames…"
    return true
  }

  @Synchronized fun finish(entry:CachedResultPreview) { entry.loading=false }
}

/** Durable device cache: successful preview tiles survive tab switches and app relaunches. */
internal object ResultPreviewDiskCache {
  private fun folder(context:Context,key:String):File {
    val keyHash=MessageDigest.getInstance("SHA-256").digest(key.toByteArray()).joinToString(""){"%02x".format(it)}
    return File(context.filesDir,"result-previews/$keyHash")
  }
  fun load(context:Context,key:String):Pair<List<Pair<Double,android.graphics.Bitmap>>,String>? = runCatching {
    val dir=folder(context,key);val manifest=File(dir,"manifest.json")
    if(!manifest.isFile)return null
    val json=JSONObject(manifest.readText());val arr=json.getJSONArray("frames")
    if(arr.length()==0)return null
    val frames=(0 until arr.length()).map { i ->
      val row=arr.getJSONObject(i);val file=File(dir,row.getString("file"))
      if(!file.isFile || file.length()==0L) return null
      val bitmap=android.graphics.BitmapFactory.decodeFile(file.absolutePath)?:return null
      row.getDouble("timestampSeconds") to bitmap
    }
    dir.setLastModified(System.currentTimeMillis())
    frames to json.optString("details")
  }.getOrNull()

  fun save(context:Context,key:String,frames:List<Pair<Double,android.graphics.Bitmap>>,details:String) = runCatching {
    val dir=folder(context,key);dir.mkdirs()
    val rows=JSONArray()
    frames.forEachIndexed { index,(time,bitmap) ->
      val name="frame-${index+1}.jpg";val final=File(dir,name);val temp=File(dir,"$name.tmp")
      FileOutputStream(temp).use { stream -> if(!bitmap.compress(android.graphics.Bitmap.CompressFormat.JPEG,90,stream)) error("Could not cache preview image") }
      if(final.exists())final.delete()
      if(!temp.renameTo(final))error("Could not commit preview image cache")
      rows.put(JSONObject().put("timestampSeconds",time).put("file",name))
    }
    val temp=File(dir,"manifest.json.tmp")
    temp.writeText(JSONObject().put("version",1).put("details",details).put("frames",rows).toString())
    val final=File(dir,"manifest.json");if(final.exists())final.delete()
    if(!temp.renameTo(final))error("Could not commit preview manifest cache")
    val root=dir.parentFile?:return@runCatching
    var total=root.listFiles()?.sumOf { child -> if(child.isDirectory)child.listFiles()?.sumOf{it.length()}?:0L else child.length() }?:0L
    if(total>256L*1024*1024) {
      root.listFiles()?.filter{it.isDirectory&&it!=dir}?.sortedBy{it.lastModified()}?.forEach { old ->
        if(total<=256L*1024*1024)return@forEach
        val bytes=old.listFiles()?.sumOf{it.length()}?:0L
        old.deleteRecursively();total-=bytes
      }
    }
  }
}

@Composable
private fun ResultPreviewSection(projectId:String, endpoint:String, token:String, rawPath:String, facePath:String, upscaledPath:String, rawArtifactId:String, faceArtifactId:String, upscaledArtifactId:String, kind:String, onKindChange:(String)->Unit, onZoom:(List<Pair<Double,android.graphics.Bitmap>>,Int,String)->Unit) {
  val context=LocalContext.current
  val hasFace=facePath.isNotBlank() && facePath!="null"
  val hasUpscale=upscaledPath.isNotBlank() && upscaledPath!="null"
  val selectedArtifactPath=when(kind){"face"->facePath;"upscaled"->upscaledPath;else->rawPath}
  val selectedArtifactId=when(kind){"face"->faceArtifactId;"upscaled"->upscaledArtifactId;else->rawArtifactId}
  val previewKey=remember(projectId,kind,selectedArtifactPath,selectedArtifactId) {
    // Artifact identity, rather than a reusable filename, keeps rerenders distinct.
    "$projectId|$kind|${selectedArtifactId.ifBlank{selectedArtifactPath}}|source-rendered-first-v2"
  }
  val preview=remember(previewKey) { ResultPreviewCache.get(previewKey) }
  var retryGeneration by remember(previewKey) { mutableIntStateOf(0) }
  LaunchedEffect(previewKey,endpoint,token,retryGeneration) {
    if(selectedArtifactPath.isBlank() || selectedArtifactPath=="null") { preview.message="This result version is not available.";return@LaunchedEffect }
    if(!ResultPreviewCache.begin(preview,retryGeneration>0)) return@LaunchedEffect
    try {
      if(retryGeneration==0) {
        val saved=withContext(Dispatchers.IO){ResultPreviewDiskCache.load(context,previewKey)}
        if(saved!=null) {
          preview.frames=saved.first;preview.details=saved.second
          preview.message="Source and rendered first frames · saved preview"
          return@LaunchedEffect
        }
      }
      if(selectedArtifactId.isBlank()) {
        val current=withContext(Dispatchers.IO){StudioApi.json(endpoint,token,"GET","/api/v1/projects/$projectId")}
        val currentPath=when(kind){"face"->current.optString("face_path");"upscaled"->current.optString("upscale_path");else->current.optString("raw_path")}
        if(currentPath!=selectedArtifactPath) { preview.message="A newer result is being synced. This preview will refresh automatically.";return@LaunchedEffect }
      }
      val manifestRoute=if(selectedArtifactId.isNotBlank())"/api/v1/output-artifacts/$selectedArtifactId/previews" else "/api/v1/projects/$projectId/result-previews/$kind"
      val manifest=JSONObject(withContext(Dispatchers.IO){StudioApi.request(endpoint,token,"GET",manifestRoute).decodeToString()})
      val meta=manifest.optJSONObject("metadata") ?: if(selectedArtifactId.isBlank())runCatching{JSONObject(withContext(Dispatchers.IO){StudioApi.request(endpoint,token,"GET","/api/v1/projects/$projectId/result/settings").decodeToString()})}.getOrNull() else null
      if(meta!=null) {
        val cache=when(meta.optString("cache","off")) { "tea" -> "TeaCache ${meta.optDouble("cacheMultiplier",1.5)}×";"mag" -> "MagCache ${meta.optDouble("cacheMultiplier",1.5)}×";else -> "Cache off" }
        val generation=meta.optDouble("generationTimeSeconds",0.0);val upscale=meta.optDouble("upscaleSeconds",0.0);val total=meta.optDouble("totalProcessingSeconds",generation+upscale)
        preview.details="${meta.optString("model","SCAIL-2")} · ${meta.optString("steps","?")} steps · $cache · ${meta.optString("deliveredDimensions",manifest.optString("width")+"×"+manifest.optString("height"))} · ${meta.optInt("frames",manifest.optJSONArray("frames")?.length()?:0)} frames · ${formatElapsed(generation)} render · ${formatElapsed(upscale)} upscale · ${formatElapsed(total)} total"
      }
      val loaded=mutableListOf<Pair<Double,android.graphics.Bitmap>>()
      val sourcePreview=manifest.optJSONObject("sourcePreview")
      if(sourcePreview!=null) {
        val bytes=withContext(Dispatchers.IO){StudioApi.request(endpoint,token,"GET",sourcePreview.getString("url"))}
        val bitmap=decodeStudioImage(bytes)?:throw IllegalStateException("The source frame could not be decoded")
        loaded.add(sourcePreview.optDouble("timestampSeconds",0.0) to bitmap)
      }
      val array=manifest.getJSONArray("frames")
      for(i in 0 until array.length()) {
        val frame=array.getJSONObject(i)
        val bytes=withContext(Dispatchers.IO){StudioApi.request(endpoint,token,"GET",frame.getString("url"))}
        val bitmap=decodeStudioImage(bytes)
          ?: throw IllegalStateException("Preview frame ${i+1} could not be decoded")
        loaded.add(frame.getDouble("timestampSeconds") to bitmap)
        preview.message="Loading source and rendered first frames · ${loaded.size}/${array.length()+if(sourcePreview!=null)1 else 0}"
      }
      preview.frames=loaded.toList()
      withContext(Dispatchers.IO){ResultPreviewDiskCache.save(context,previewKey,loaded,preview.details)}
      preview.message=if(loaded.isEmpty())"No frame previews are available." else if(sourcePreview!=null)"First selected source frame · first rendered frame" else if(selectedArtifactId.isNotBlank())"Source preview unavailable · showing the first rendered frame" else "First rendered frame"
    } catch(e:CancellationException) { throw e }
      catch(e:Exception) {
        preview.message=if(preview.frames.isNotEmpty())"${preview.frames.size} static preview images available · remaining image could not load" else "Frame previews unavailable · ${e.message?:"check connection"}"
    } finally {
      ResultPreviewCache.finish(preview)
      }
  }
  Row(horizontalArrangement=Arrangement.spacedBy(6.dp)){FilterChip(selected=kind=="raw",onClick={onKindChange("raw")},label={Text("Raw")});if(hasFace)FilterChip(selected=kind=="face",onClick={onKindChange("face")},label={Text("FaceForge")});if(hasUpscale)FilterChip(selected=kind=="upscaled",onClick={onKindChange("upscaled")},label={Text("2× Upscaled")})}
  if(preview.details.isNotBlank()) Text(preview.details,style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
  if(preview.frames.isEmpty()) {
    Text(preview.message,style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
    if(preview.message.startsWith("Frame previews unavailable") || preview.message.startsWith("No frame previews")) {
      TextButton(onClick={retryGeneration++},enabled=!preview.loading){Text("Retry preview")}
    }
  }
  else {
    Text(preview.message,style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
    Row(Modifier.fillMaxWidth(),horizontalArrangement=Arrangement.spacedBy(6.dp)) {
      preview.frames.forEachIndexed { index,entry ->
        val time=entry.first;val bitmap=entry.second
        val interval=if(preview.frames.size==1)"Rendered" else if(index==0)"Source" else "Rendered"
        Column(Modifier.weight(1f).clickable{onZoom(preview.frames,index,kind)}) {
          Image(bitmap.asImageBitmap(),null,Modifier.fillMaxWidth().aspectRatio(16f/9f).clip(RoundedCornerShape(8.dp)),contentScale=ContentScale.Fit)
          Text("$interval · ${"%.2f".format(time)} s",style=MaterialTheme.typography.labelSmall,maxLines=1)
        }
      }
    }
  }
}

private fun formatElapsed(seconds:Double):String {
  val total=seconds.coerceAtLeast(0.0).roundToInt()
  if(total<60) return "${total}s"
  val minutes=total/60; val remaining=total%60
  if(minutes<60) return "${minutes}m ${remaining}s"
  return "${minutes/60}h ${minutes%60}m"
}

@Composable
private fun PresetMenu(value: String, options: List<String>, onChange:(String)->Unit) = CacheMenu(value,options,"Quality preset",onChange=onChange)

@Composable
private fun FaceIdentityPreview(endpoint:String,token:String,identity:String,rawArtifactId:String,localReference:android.graphics.Bitmap?,onOpen:(android.graphics.Bitmap,String)->Unit) {
  var preview by remember(identity,rawArtifactId,endpoint,localReference) { mutableStateOf<android.graphics.Bitmap?>(null) }
  var message by remember(identity,rawArtifactId,endpoint,localReference) { mutableStateOf("") }
  LaunchedEffect(identity,rawArtifactId,endpoint,token,localReference) {
    preview=null;message=""
    if(identity.isBlank() || identity=="Off") return@LaunchedEffect
    if(identity=="Use reference photo’s face" && rawArtifactId.isBlank()) {
      preview=localReference
      if(localReference==null) message="The approved reference preview is still loading."
      return@LaunchedEffect
    }
    try {
      val route=if(identity=="Use reference photo’s face") "/api/v1/output-artifacts/$rawArtifactId/reference-preview" else "/api/v1/face-library/preview?name=${StudioApi.encodePath(identity)}"
      val bytes=withContext(Dispatchers.IO) { StudioApi.request(endpoint,token,"GET",route) }
      preview=decodeStudioImage(bytes)
      if(preview==null) message="This identity preview is unavailable."
    } catch(e:CancellationException) { throw e }
      catch(_:Exception) { message="This identity preview is unavailable. Refresh the face library or choose another identity." }
  }
  val shown=preview
  if(shown!=null) Row(verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(10.dp)) {
    Image(shown.asImageBitmap(),"Selected FaceForge identity",Modifier.size(80.dp).clip(RoundedCornerShape(10.dp)).clickable { onOpen(shown,"Selected FaceForge identity") },contentScale=ContentScale.Fit)
    Text(if(identity=="Use reference photo’s face") "Approved reference used for this render · tap to enlarge" else "Saved identity · tap to enlarge",style=MaterialTheme.typography.bodySmall)
  } else if(message.isNotBlank()) Text(message,style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
}

@Composable
@OptIn(ExperimentalMaterial3Api::class)
private fun CacheMenu(value: String, options: List<String>, label:String="Setting", enabled:Boolean=true, onChange:(String)->Unit) {
  var expanded by remember { mutableStateOf(false) }
  ExposedDropdownMenuBox(expanded=expanded,onExpandedChange={if(enabled)expanded=!expanded}) {
    OutlinedTextField(value=value,onValueChange={},readOnly=true,enabled=enabled,label={Text(label)},trailingIcon={ExposedDropdownMenuDefaults.TrailingIcon(expanded)},modifier=Modifier.menuAnchor().fillMaxWidth())
    ExposedDropdownMenu(expanded=expanded,onDismissRequest={expanded=false}) { options.forEach { DropdownMenuItem(text={Text(it)},onClick={onChange(it);expanded=false}) } }
  }
}

@Composable
private fun FlowStep(number:String,title:String,detail:String,done:Boolean) {
  Card(Modifier.fillMaxWidth(),shape=RoundedCornerShape(18.dp),colors=CardDefaults.cardColors(containerColor=if(done) MaterialTheme.colorScheme.primary.copy(alpha=.08f) else MaterialTheme.colorScheme.surfaceContainerLow)) {
    Row(Modifier.padding(14.dp),verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(12.dp)) {
      Box(Modifier.size(36.dp).background(if(done) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.outlineVariant,CircleShape),contentAlignment=Alignment.Center){Text(if(done) "✓" else number,color=if(done) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurface,fontWeight=FontWeight.Bold)}
      Column(Modifier.weight(1f),verticalArrangement=Arrangement.spacedBy(4.dp)){Text(title,style=MaterialTheme.typography.titleMedium,fontWeight=FontWeight.Bold);Text(detail,style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)}
      Text(if(done) "Complete" else "To do",style=MaterialTheme.typography.labelSmall,color=if(done) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant)
    }
  }
}

@Composable
private fun OptionSection(title:String,status:String,content:@Composable ColumnScope.()->Unit) {
  Card(Modifier.fillMaxWidth(),shape=RoundedCornerShape(18.dp),colors=CardDefaults.cardColors(containerColor=MaterialTheme.colorScheme.surfaceContainerLow)) {
    Column(Modifier.padding(16.dp).selectableGroup(),verticalArrangement=Arrangement.spacedBy(8.dp)) {
      Text(title,style=MaterialTheme.typography.titleMedium,fontWeight=FontWeight.Bold)
      Text(status,style=MaterialTheme.typography.bodySmall,color=if(status.startsWith("Complete")) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant)
      content()
    }
  }
}

@Composable
private fun ChoiceRow(title:String,description:String,selected:Boolean,enabled:Boolean,onClick:()->Unit) {
  Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(if(selected) MaterialTheme.colorScheme.primary.copy(alpha=.08f) else MaterialTheme.colorScheme.surface).selectable(selected=selected,enabled=enabled,role=Role.RadioButton,onClick=onClick).heightIn(min=64.dp).padding(8.dp),verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(4.dp)) {
    RadioButton(selected=selected,onClick=null,enabled=enabled)
    Column(Modifier.weight(1f),verticalArrangement=Arrangement.spacedBy(3.dp)){Text(title,style=MaterialTheme.typography.labelLarge);Text(description,style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)}
  }
}

@Composable
private fun CompletionCheck(title:String,complete:Boolean) {
  Row(Modifier.fillMaxWidth(),verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(8.dp)) {
    Text(if(complete) "✓" else "○",color=if(complete) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant)
    Text(title,Modifier.weight(1f),style=MaterialTheme.typography.bodyMedium)
    Text(if(complete) "Complete" else "To do",style=MaterialTheme.typography.labelSmall,color=if(complete) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant)
  }
}
