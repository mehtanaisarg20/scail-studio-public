package com.example.scailstudio

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.PersistableBundle
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicBoolean

/** Creation jobs that end independently and never own an automatic finishing chain. */
internal fun isStandaloneCreationJob(kind: String): Boolean =
  kind in listOf("track", "mask_preview", "qwen", "reference_prepare")

/** Small durable journal shared by Compose, the monitor service, and transfer jobs. */
internal object BackgroundOperationStore {
  private const val PREFS = "scail-background-operations"
  private const val ROWS = "rows"
  private val lock = Any()
  private val cacheLock = Any()

  private fun prefs(context: Context) = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
  private fun read(context: Context): JSONArray = runCatching { JSONArray(prefs(context).getString(ROWS, "[]")) }.getOrElse { JSONArray() }

  fun all(context: Context): List<JSONObject> = synchronized(lock) {
    val rows = read(context)
    (0 until rows.length()).mapNotNull { rows.optJSONObject(it)?.let { row -> JSONObject(row.toString()) } }
  }

  fun get(context: Context, id: String): JSONObject? = all(context).firstOrNull { it.optString("id") == id }

  fun put(context: Context, operation: JSONObject) = synchronized(lock) {
    val id = operation.optString("id").ifBlank { UUID.randomUUID().toString() }
    operation.put("id", id)
    val old = read(context)
    val next = JSONArray()
    for (i in 0 until old.length()) {
      val row = old.optJSONObject(i) ?: continue
      if (row.optString("id") != id) next.put(row)
    }
    // An updated operation is the newest entry. In particular, a transfer
    // transitioning from active to complete must not be trimmed as old history.
    next.put(JSONObject(operation.toString()))
    // Bound the journal while keeping active work and the latest history entries.
    val rows=(0 until next.length()).mapNotNull { next.optJSONObject(it) }
    val active=rows.filter { it.optString("state") in listOf("queued", "running", "reconnecting") }
    val terminal=rows.filterNot { it.optString("state") in listOf("queued", "running", "reconnecting") }.takeLast(40)
    val trimmed=JSONArray().also { out -> (active+terminal).distinctBy { it.optString("id") }.forEach(out::put) }
    prefs(context).edit().putString(ROWS, trimmed.toString()).commit()
  }

  fun update(context: Context, id: String, block: JSONObject.() -> Unit) = synchronized(lock) {
    val rows=read(context)
    val current=(0 until rows.length()).mapNotNull{rows.optJSONObject(it)}.firstOrNull{it.optString("id")==id} ?: return@synchronized
    val copy=JSONObject(current.toString());copy.block();put(context,copy)
  }

  fun newMonitor(context: Context, endpoint: String, projectId: String, jobId: String): JSONObject {
    val existing = get(context, "job:$jobId")
    if (existing != null) return existing
    return JSONObject().put("id", "job:$jobId").put("type", "monitor").put("state", "queued")
      .put("endpoint", endpoint).put("projectId", projectId).put("jobId", jobId)
      .put("createdAt", System.currentTimeMillis()).put("updatedAt", System.currentTimeMillis())
      .also { put(context, it) }
  }

  fun newTransfer(context: Context, fields: JSONObject): JSONObject {
    val key = fields.optString("intentKey")
    if (key.isNotBlank()) all(context).firstOrNull {
      it.optString("intentKey") == key && it.optString("state") in listOf("queued", "running", "reconnecting", "complete")
    }?.let { return it }
    val row = JSONObject(fields.toString()).put("id", fields.optString("id").ifBlank { UUID.randomUUID().toString() })
      .put("state", "queued").put("createdAt", System.currentTimeMillis()).put("updatedAt", System.currentTimeMillis())
    put(context, row)
    return row
  }

  fun activeMonitors(context: Context): List<JSONObject> = all(context).filter {
    it.optString("type") == "monitor" && it.optString("state") in listOf("queued", "running", "reconnecting")
  }

  fun active(context: Context): List<JSONObject> = all(context).filter {
    it.optString("state") in listOf("queued", "running", "reconnecting")
  }

  fun cancelUploadsForProject(context: Context, projectId: String, message: String) {
    if (projectId.isBlank()) return
    all(context).filter {
      it.optString("type") == "transfer" && it.optString("transferKind") == "upload" &&
        it.optString("projectId") == projectId && it.optString("state") in listOf("queued", "running", "reconnecting")
    }.forEach { row ->
      val id=row.optString("id")
      update(context,id) {
        put("cancelRequested",true).put("state","canceled").put("message",message).put("updatedAt",System.currentTimeMillis())
      }
      if(Build.VERSION.SDK_INT>=24) {
        val jobId=(id.hashCode() and 0x7fffffff).coerceAtLeast(1)
        context.getSystemService(JobScheduler::class.java)?.cancel(jobId)
      }
    }
  }

  fun setForeground(context: Context, value: Boolean) {
    prefs(context).edit().putBoolean("appForeground", value).apply()
  }

  fun cacheFile(context: Context, projectId: String, key: String): File {
    val safeProject = projectId.filter { it.isLetterOrDigit() || it == '-' || it == '_' }.take(100)
    val safeKey = MessageDigest.getInstance("SHA-256").digest(key.toByteArray()).joinToString("") { "%02x".format(it) }
    return File(File(context.filesDir, "background-assets/$safeProject"), safeKey)
  }

  fun cacheBytes(context:Context,projectId:String,key:String,bytes:ByteArray) = synchronized(cacheLock) {
    val target=cacheFile(context,projectId,key)
    if(!target.isFile || target.length()==0L) {
      target.parentFile?.mkdirs()
      val temp=File(target.parentFile,"${target.name}.${UUID.randomUUID()}.tmp")
      try {
        FileOutputStream(temp).use { it.write(bytes);it.fd.sync() }
        if(target.exists()) target.delete()
        check(temp.renameTo(target)) { "Could not commit a cached preview asset" }
      } finally { temp.delete() }
    }
  }
}

internal object BackgroundNotifications {
  const val CHANNEL = "scail-active-work"
  const val NOTIFICATION_ID = 7301

  fun ensureChannel(context: Context) {
    if (Build.VERSION.SDK_INT >= 26) {
      val manager = context.getSystemService(NotificationManager::class.java)
      manager.createNotificationChannel(NotificationChannel(CHANNEL, "SCAIL active work", NotificationManager.IMPORTANCE_LOW).apply {
        description = "Progress and completion for SCAIL jobs and requested transfers"
        setShowBadge(true)
      })
    }
  }

  fun notification(context: Context, title: String, message: String, progress: Int? = null, operationId: String = "", cancel: Boolean = false, ongoing:Boolean=progress!=null): Notification {
    ensureChannel(context)
    val open = Intent(context, MainActivity::class.java).putExtra("openJobs", true).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
    val openIntent = PendingIntent.getActivity(context, 7302, open, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    val builder = NotificationCompat.Builder(context, CHANNEL)
      .setSmallIcon(android.R.drawable.stat_sys_download)
      .setContentTitle(title).setContentText(message).setStyle(NotificationCompat.BigTextStyle().bigText(message))
      .setContentIntent(openIntent).setOnlyAlertOnce(true).setOngoing(ongoing).setAutoCancel(!ongoing)
      .setPriority(NotificationCompat.PRIORITY_LOW)
    if (progress != null) builder.setProgress(100, progress.coerceIn(0, 100), false)
    if (cancel && operationId.isNotBlank()) {
      val cancelIntent = PendingIntent.getService(context, operationId.hashCode(),
        Intent(context, BackgroundSyncService::class.java).setAction(BackgroundSyncService.ACTION_CANCEL).putExtra("operationId", operationId),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
      builder.addAction(0, "Cancel task", cancelIntent)
    }
    return builder.build()
  }
}

/** Owns remote job polling so activity/composable disposal cannot stop progress synchronization. */
class BackgroundSyncService : Service() {
  companion object {
    const val ACTION_MONITOR = "com.scailstudio.action.MONITOR"
    const val ACTION_TRANSFER = "com.scailstudio.action.TRANSFER"
    const val ACTION_CANCEL = "com.scailstudio.action.CANCEL"
    const val ACTION_CONNECTION_WATCH = "com.scailstudio.action.CONNECTION_WATCH"
    const val ACTION_STOP_CONNECTION_WATCH = "com.scailstudio.action.STOP_CONNECTION_WATCH"

    fun startMonitor(context: Context, operationId: String) = start(context,
      Intent(context, BackgroundSyncService::class.java).setAction(ACTION_MONITOR).putExtra("operationId", operationId))
    fun startTransferFallback(context: Context, operationId: String) = start(context,
      Intent(context, BackgroundSyncService::class.java).setAction(ACTION_TRANSFER).putExtra("operationId", operationId))
    fun cancelTransfer(context:Context,operationId:String) {
      if(operationId.isBlank()) return
      start(context,Intent(context,BackgroundSyncService::class.java).setAction(ACTION_CANCEL).putExtra("operationId",operationId))
    }
    fun startConnectionWatch(context:Context) {
      context.getSharedPreferences("scail-studio", Context.MODE_PRIVATE).edit().putBoolean("backgroundConnectionEnabled",true).putBoolean("backgroundConnectionManuallyStopped",false).putString("backgroundConnectionState","checking").putLong("backgroundConnectionCheckedAt",System.currentTimeMillis()).apply()
      start(context,Intent(context,BackgroundSyncService::class.java).setAction(ACTION_CONNECTION_WATCH))
    }
    fun stopConnectionWatch(context:Context) {
      context.getSharedPreferences("scail-studio", Context.MODE_PRIVATE).edit().putBoolean("backgroundConnectionEnabled",false).putBoolean("backgroundConnectionManuallyStopped",true).apply()
      start(context,Intent(context,BackgroundSyncService::class.java).setAction(ACTION_STOP_CONNECTION_WATCH))
    }
    private fun start(context: Context, intent: Intent) {
      if (Build.VERSION.SDK_INT >= 26) ContextCompat.startForegroundService(context, intent) else context.startService(intent)
    }
  }

  private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
  private val running = mutableMapOf<String, Job>()

  override fun onBind(intent: Intent?): IBinder? = null

  override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
    val id = intent?.getStringExtra("operationId").orEmpty()
    val op = BackgroundOperationStore.get(this, id)
    val title = if (op?.optString("type") == "transfer") "SCAIL · ${op.optString("label", "Transfer")}" else "SCAIL · Working on your PC"
    startForeground(BackgroundNotifications.NOTIFICATION_ID, BackgroundNotifications.notification(this, title, "Connecting to the PC…", 0, id, true))
    when (intent?.action) {
      ACTION_CANCEL -> serviceScope.launch { cancelOperation(id, startId) }
      ACTION_TRANSFER -> launchOnce(id) { runTransferWithRetry(id) }
      ACTION_MONITOR -> launchOnce(id) { monitor(id) }
      ACTION_CONNECTION_WATCH -> launchOnce("connection-watch") { monitorConnection() }
      ACTION_STOP_CONNECTION_WATCH -> {
        running.remove("connection-watch")?.cancel()
        getSharedPreferences("scail-studio", MODE_PRIVATE).edit().putString("backgroundConnectionState","stopped").apply()
        if (running.isEmpty() && BackgroundOperationStore.active(this).isEmpty()) { stopForeground(STOP_FOREGROUND_REMOVE);stopSelf(startId) }
        else BackgroundOperationStore.activeMonitors(this).firstOrNull()?.let { updateNotification(it.optString("id"),null,"PC health monitor stopped · active job monitoring continues") }
      }
      else -> {
        BackgroundOperationStore.activeMonitors(this).forEach { row -> launchOnce(row.optString("id")) { monitor(row.optString("id")) } }
        BackgroundOperationStore.active(this).filter { it.optString("type") == "transfer" && Build.VERSION.SDK_INT < 34 }.forEach { row ->
          launchOnce(row.optString("id")) { runTransferWithRetry(row.optString("id")) }
        }
        if(getSharedPreferences("scail-studio", MODE_PRIVATE).getBoolean("backgroundConnectionEnabled",false)) launchOnce("connection-watch") { monitorConnection() }
      }
    }
    if(running.isEmpty() && BackgroundOperationStore.active(this).isEmpty() && !getSharedPreferences("scail-studio", MODE_PRIVATE).getBoolean("backgroundConnectionEnabled",false)) {
      stopForeground(STOP_FOREGROUND_REMOVE)
      stopSelf(startId)
    }
    return START_STICKY
  }

  private suspend fun monitorConnection() {
    val prefs=getSharedPreferences("scail-studio",MODE_PRIVATE)
    var delayMs=5000L
    while(prefs.getBoolean("backgroundConnectionEnabled",false)) {
      val endpoint=prefs.getString("endpoint","").orEmpty()
      val token=TokenVault.decrypt(prefs.getString("tokenCipher","").orEmpty())
      try {
        require(endpoint.isNotBlank() && token.isNotBlank()) { "Pair the app with your PC in Connect." }
        val response=StudioApi.request(endpoint,token,"GET","/health").decodeToString()
        val ok=org.json.JSONObject(response).optBoolean("ok",false)
        require(ok) { "The companion did not report healthy." }
        prefs.edit().putString("backgroundConnectionState","connected").putLong("backgroundConnectionCheckedAt",System.currentTimeMillis()).remove("backgroundConnectionError").apply()
        if(BackgroundOperationStore.activeMonitors(this).isEmpty()) getSystemService(NotificationManager::class.java).notify(BackgroundNotifications.NOTIFICATION_ID,
          BackgroundNotifications.notification(this,"SCAIL · PC connected","Keeping the saved PC connection checked while the app is in the background.",null,ongoing=true))
        delayMs=15000L
      } catch(e:CancellationException) { throw e }
      catch(e:Exception) {
        val message=e.message.orEmpty().take(180)
        prefs.edit().putString("backgroundConnectionState","reconnecting").putLong("backgroundConnectionCheckedAt",System.currentTimeMillis()).putString("backgroundConnectionError",message).apply()
        if(BackgroundOperationStore.activeMonitors(this).isEmpty()) getSystemService(NotificationManager::class.java).notify(BackgroundNotifications.NOTIFICATION_ID,
          BackgroundNotifications.notification(this,"SCAIL · Reconnecting","PC connection check failed · ${message.ifBlank { "check Tailscale or Wi-Fi" }}",null,ongoing=true))
        delay(delayMs);delayMs=(delayMs*2).coerceAtMost(60000L)
      }
    }
  }

  private fun launchOnce(id: String, task: suspend () -> Unit) {
    if (id.isBlank() || running[id]?.isActive == true) return
    running[id] = serviceScope.launch {
      try { task() }
      catch (e: CancellationException) { throw e }
      catch (e: Exception) { BackgroundOperationStore.update(this@BackgroundSyncService, id) {
        put("state", "reconnecting").put("message", "Reconnecting · ${e.message.orEmpty().take(180)}").put("updatedAt", System.currentTimeMillis())
      } }
      finally {
        running.remove(id)
        if (running.isEmpty() && BackgroundOperationStore.active(this@BackgroundSyncService).isEmpty() && !getSharedPreferences("scail-studio", MODE_PRIVATE).getBoolean("backgroundConnectionEnabled",false)) {
          stopForeground(STOP_FOREGROUND_REMOVE);stopSelf()
        }
      }
    }
  }

  private suspend fun runTransferWithRetry(id:String) {
    var pause=2000L
    while(true) {
      val row=BackgroundOperationStore.get(this,id)?:return
      if(row.optString("state") in listOf("complete","failed","canceled")) return
      try { BackgroundTransferRunner.run(this,id);return }
      catch(e:CancellationException){throw e}
      catch(e:Exception){
        BackgroundOperationStore.update(this,id){put("state","reconnecting").put("message","Reconnecting · ${e.message.orEmpty().take(180)}").put("updatedAt",System.currentTimeMillis())}
        getSystemService(NotificationManager::class.java).notify(BackgroundNotifications.NOTIFICATION_ID,
          BackgroundNotifications.notification(this,"SCAIL · ${row.optString("label","Transfer")}","Network interrupted · saved progress will resume",null,id,false))
        delay(pause);pause=(pause*2).coerceAtMost(30000L)
        BackgroundOperationStore.update(this,id){if(optString("state")=="reconnecting")put("state","queued")}
      }
    }
  }

  private suspend fun monitor(operationId: String) {
    val context = this
    var op = BackgroundOperationStore.get(context, operationId) ?: return
    val endpoint = op.optString("endpoint").ifBlank { context.getSharedPreferences("scail-studio", MODE_PRIVATE).getString("endpoint", "").orEmpty() }
    val token = TokenVault.decrypt(context.getSharedPreferences("scail-studio", MODE_PRIVATE).getString("tokenCipher", "").orEmpty())
    if (endpoint.isBlank() || token.isBlank()) {
      BackgroundOperationStore.update(context, operationId) { put("state", "failed").put("message", "Reconnect to the PC and check pairing in Connect.") }
      postFinal(operationId, "Reconnect to the PC and check pairing in Connect.")
      return
    }
    var currentJobId = op.optString("currentJobId").ifBlank { op.optString("jobId") }
    var retryMs = 2000L
    while (true) {
      try {
        val response = JSONObject(withContext(Dispatchers.IO) { StudioApi.request(endpoint, token, "GET", "/api/v1/jobs/$currentJobId").decodeToString() })
        val job = response.optJSONObject("job") ?: error("PC returned a job update without details")
        val state = job.optString("status")
        val stage = job.optString("stage").ifBlank { state }
        val message = job.optString("message").ifBlank { stage }
        BackgroundOperationStore.update(context, operationId) {
          if (!has("rootKind")) put("rootKind", job.optString("kind"))
          put("currentJobId", currentJobId).put("currentJobJson", job.toString())
            .put("state", if (state in listOf("complete", "failed", "blocked", "canceled", "interrupted")) "running" else "running")
            .put("stage", stage).put("message", message.take(300)).put("progress", job.optDouble("progress", 0.0))
            .put("updatedAt", System.currentTimeMillis()).put("lastSyncAt", System.currentTimeMillis())
        }
        updateNotification(operationId, job)
        retryMs = 2000L
        if (state in listOf("failed", "blocked", "canceled", "interrupted")) {
          val error = job.optString("error").ifBlank { message }
          BackgroundOperationStore.update(context, operationId) { put("state", state).put("message", error.take(300)).put("finishedAt", System.currentTimeMillis()) }
          postFinal(operationId, error)
          return
        }
        if (state == "complete") {
          // These creation jobs do not own finishing children. Publish their
          // terminal state before optional downloads so the editor unlocks.
          if (isStandaloneCreationJob(job.optString("kind"))) {
            BackgroundOperationStore.update(context, operationId) {
              put("state", "complete").put("stage", "complete").put("message", message)
                .put("finishedAt", System.currentTimeMillis()).put("progress", 1.0)
            }
            val kind=job.optString("kind")
            postFinal(operationId, when(kind) { "mask_preview" -> "Mask check complete. Review the result."; "track" -> "Your person mask is ready to review."; "qwen" -> "Your Qwen guide is ready to review."; else -> "Your prepared reference is ready to review." })
            // Cache only this stage's assets in the background, after the UI
            // can continue. A failed download never changes completion state.
            if(kind in listOf("qwen","reference_prepare","track")) {
              val assetWarning=runCatching { cacheStandaloneAssets(endpoint,token,op.optString("projectId"),kind) }.exceptionOrNull()?.message.orEmpty().take(180)
              if(assetWarning.isNotBlank()) BackgroundOperationStore.update(context,operationId) { put("assetSyncWarning",assetWarning) }
            }
            return
          }
          val jobs = JSONArray(withContext(Dispatchers.IO) { StudioApi.request(endpoint, token, "GET", "/api/v1/jobs").decodeToString() })
          val created = job.optDouble("created", 0.0)
          val child = (0 until jobs.length()).mapNotNull { jobs.optJSONObject(it) }
            .filter { it.optString("project_id") == op.optString("projectId") && it.optString("status") in listOf("queued", "running", "cancelling") }
            .filter { it.optString("id") != currentJobId && it.optDouble("created", 0.0) >= created }
            .minByOrNull { it.optDouble("created", 0.0) }
          if (child != null) {
            currentJobId = child.optString("id")
            BackgroundOperationStore.update(context, operationId) {
              put("currentJobId", currentJobId).put("stage", child.optString("stage", child.optString("kind")))
                .put("message", child.optString("message", "Continuing the next requested stage")).put("progress", child.optDouble("progress", 0.0))
            }
            continue
          }
          BackgroundOperationStore.update(context, operationId) { put("state", "complete").put("stage", "complete").put("message", "PC work complete; saving available previews").put("finishedAt",System.currentTimeMillis()).put("progress",1.0) }
          postFinal(operationId, "Your PC job is complete. Available previews are being saved.")
          // Result caching continues after the completed PC work has unlocked
          // the interface; an unavailable asset cannot make the job run again.
          val assetWarning=runCatching { cacheCompletionAssets(endpoint, token, op.optString("projectId"), job.optString("kind")) }
            .exceptionOrNull()?.message?.take(180).orEmpty()
          BackgroundOperationStore.update(context, operationId) {
            put("state", "complete").put("stage", "complete")
              .put("message", if(assetWarning.isBlank()) "Complete · results saved on this phone" else "Complete · a preview will load when opened")
              .put("assetSyncWarning",assetWarning).put("finishedAt", System.currentTimeMillis()).put("progress", 1.0)
          }
          postFinal(operationId, if(assetWarning.isBlank()) "Your SCAIL job and available previews are ready." else "Your PC job is complete. Open its result to load any missing previews.")
          return
        }
        delay(5000)
      } catch (e: CancellationException) { throw e }
      catch (e: Exception) {
        BackgroundOperationStore.update(context, operationId) {
          put("state", "reconnecting").put("message", "Reconnecting · last PC update ${System.currentTimeMillis() - optLong("lastSyncAt", 0L)} ms ago")
            .put("lastError", e.message.orEmpty().take(240)).put("updatedAt", System.currentTimeMillis())
        }
        updateNotification(operationId, null, "Reconnecting to the PC · your job remains saved")
        delay(retryMs); retryMs = (retryMs * 2).coerceAtMost(30000L)
      }
    }
  }

  private suspend fun cacheStandaloneAssets(endpoint:String, token:String, projectId:String, kind:String) {
    if(projectId.isBlank()) return
    val project=StudioApi.json(endpoint,token,"GET","/api/v1/projects/$projectId")
    when(kind) {
      "qwen" -> {
        val sha=project.optString("guide_sha256").takeUnless { it=="null" }.orEmpty()
        if(sha.isNotBlank()) cacheAsset(endpoint,token,projectId,"guide:$sha","/api/v1/projects/$projectId/result/guide?sha256=$sha")
      }
      "reference_prepare" -> {
        val prepared=project.optJSONObject("prepared_reference")
        val id=prepared?.optString("id").orEmpty()
        if(id.isNotBlank() && prepared?.optString("status")=="ready") {
          cacheAsset(endpoint,token,projectId,"prepared:$id:image","/api/v1/projects/$projectId/prepared-references/$id/image")
          cacheAsset(endpoint,token,projectId,"prepared:$id:mask","/api/v1/projects/$projectId/prepared-references/$id/mask")
        }
      }
      "track" -> if(project.optBoolean("mask_ready",false)) {
        val frame=project.optInt("mask_start_frame",0).coerceAtLeast(0)
        cacheAsset(endpoint,token,projectId,"mask:$frame","/api/v1/projects/$projectId/mask-frame/$frame")
      }
    }
  }

  private suspend fun cacheCompletionAssets(endpoint: String, token: String, projectId: String, jobKind: String) {
    if (projectId.isBlank()) return
    // A one-frame mask check needs no render/result preview prefetch. Full mask
    // tracking caches only the reviewed mask frame. This keeps unrelated older
    // outputs from delaying the editor's Build mask action.
    if(jobKind=="mask_preview") return
    val project = StudioApi.json(endpoint, token, "GET", "/api/v1/projects/$projectId")
    val referenceSha=project.optString("reference_sha256")
    if (referenceSha.isNotBlank() && project.optString("reference_path").isNotBlank() && project.optString("reference_path") != "null")
      runCatching { cacheAsset(endpoint, token, projectId, "uploaded-reference:$referenceSha", "/api/v1/projects/$projectId/result/reference?sha256=$referenceSha") }
    val selectedFrame=getSharedPreferences("scail-studio", MODE_PRIVATE).getInt("currentFrame",0).coerceAtLeast(0)
    val videoRevision=project.optString("video_revision")
    runCatching { cacheAsset(endpoint, token, projectId, "frame:$videoRevision:$selectedFrame", "/api/v1/projects/$projectId/frame/$selectedFrame") }
    val guideSha = project.optString("guide_sha256")
    if (guideSha.isNotBlank() && guideSha != "null") runCatching {
      cacheAsset(endpoint, token, projectId, "guide:$guideSha", "/api/v1/projects/$projectId/result/guide?sha256=$guideSha")
    }
    val prepared = project.optJSONObject("prepared_reference")
    if (prepared != null && prepared.optString("status") == "ready") {
      val id = prepared.optString("id")
      if (id.isNotBlank()) {
        runCatching { cacheAsset(endpoint, token, projectId, "prepared:$id:image", "/api/v1/projects/$projectId/prepared-references/$id/image") }
        runCatching { cacheAsset(endpoint, token, projectId, "prepared:$id:mask", "/api/v1/projects/$projectId/prepared-references/$id/mask") }
      }
    }
    if (project.optBoolean("mask_ready", false)) {
      val frame = project.optInt("mask_start_frame", selectedFrame).coerceAtLeast(0)
      runCatching { cacheAsset(endpoint, token, projectId, "mask:$frame", "/api/v1/projects/$projectId/mask-frame/$frame") }
    }
    if(jobKind=="track") return
    if(jobKind !in listOf("render","finish")) return
    val artifacts = project.optJSONArray("output_artifacts") ?: JSONArray()
    for (i in 0 until artifacts.length()) {
      val artifact = artifacts.optJSONObject(i) ?: continue
      val kind = artifact.optString("kind")
      val id = artifact.optString("id")
      if (id.isBlank() || kind !in listOf("raw", "face", "upscaled")) continue
      val key = "$projectId|$kind|$id|source-rendered-first-v2"
      if (ResultPreviewDiskCache.load(this, key) != null) continue
      val manifest = StudioApi.json(endpoint, token, "GET", "/api/v1/output-artifacts/$id/previews")
      val rows = manifest.optJSONArray("frames") ?: continue
      val frames = mutableListOf<Pair<Double, android.graphics.Bitmap>>()
      manifest.optJSONObject("sourcePreview")?.let { source ->
        val bytes = StudioApi.request(endpoint, token, "GET", source.getString("url"))
        val bitmap = android.graphics.BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
        if (bitmap != null) frames += source.optDouble("timestampSeconds", 0.0) to bitmap
      }
      for (index in 0 until rows.length()) {
        val row = rows.optJSONObject(index) ?: continue
        val bytes = StudioApi.request(endpoint, token, "GET", row.getString("url"))
        val bitmap = android.graphics.BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: continue
        frames += row.optDouble("timestampSeconds", 0.0) to bitmap
      }
      if (frames.isNotEmpty()) withContext(Dispatchers.IO) { ResultPreviewDiskCache.save(this@BackgroundSyncService, key, frames, "Saved source and rendered first frames · ${manifest.optInt("width")}×${manifest.optInt("height")}") }
    }
  }

  private suspend fun cacheAsset(endpoint: String, token: String, projectId: String, key: String, route: String) {
    val target = BackgroundOperationStore.cacheFile(this, projectId, key)
    if (target.isFile && target.length() > 0) return
    val bytes = StudioApi.request(endpoint, token, "GET", route)
    withContext(Dispatchers.IO) { BackgroundOperationStore.cacheBytes(this@BackgroundSyncService,projectId,key,bytes) }
  }

  private fun updateNotification(operationId: String, job: JSONObject?, override: String? = null) {
    val row = BackgroundOperationStore.get(this, operationId) ?: return
    val stage = override ?: job?.optString("stage")?.takeIf { it.isNotBlank() } ?: row.optString("stage", "Working")
    val message = job?.optString("message")?.takeIf { it.isNotBlank() } ?: row.optString("message", "Working")
    val pct = job?.optDouble("progress")?.let { (it * 100).toInt() } ?: row.optDouble("progress", 0.0).let { (it * 100).toInt() }
    val title = "SCAIL · ${if (row.optString("type") == "monitor") "${stage}: ${message}" else row.optString("label", "Transfer")}".take(75)
    getSystemService(NotificationManager::class.java).notify(BackgroundNotifications.NOTIFICATION_ID,
      BackgroundNotifications.notification(this, title, message.take(180), pct, operationId, row.optString("type") == "monitor"))
  }

  private fun postFinal(operationId: String, message: String) {
    getSystemService(NotificationManager::class.java).notify(BackgroundNotifications.NOTIFICATION_ID,
      BackgroundNotifications.notification(this, "SCAIL · ${if (message.contains("failed", true) || message.contains("error", true)) "Needs attention" else "Ready"}", message.take(220), null, operationId, false))
  }

  private suspend fun cancelOperation(operationId: String, startId: Int) {
    val row = BackgroundOperationStore.get(this, operationId)
    if (row?.optString("type") == "monitor") {
      val endpoint = row.optString("endpoint")
      val token = TokenVault.decrypt(getSharedPreferences("scail-studio", MODE_PRIVATE).getString("tokenCipher", "").orEmpty())
      val jobId = row.optString("currentJobId").ifBlank { row.optString("jobId") }
      runCatching { StudioApi.request(endpoint, token, "POST", "/api/v1/jobs/$jobId/cancel") }
      BackgroundOperationStore.update(this, operationId) { put("state", "cancelling").put("message", "Cancellation requested from notification") }
      updateNotification(operationId,null,"Cancellation requested · waiting for the PC to confirm")
      return
    } else if (row?.optString("type") == "transfer") {
      BackgroundOperationStore.update(this, operationId) { put("cancelRequested", true).put("state", "canceled").put("message", "Transfer canceled") }
      running[operationId]?.cancel()
      if(Build.VERSION.SDK_INT>=34) runCatching { getSystemService(JobScheduler::class.java).cancel((operationId.hashCode() and 0x7fffffff).coerceAtLeast(1)) }
    }
    if(getSharedPreferences("scail-studio",MODE_PRIVATE).getBoolean("backgroundConnectionEnabled",false) && row?.optString("type")=="monitor") {
      updateNotification(operationId,null,"Cancellation requested · background PC connection remains active")
    } else if(!getSharedPreferences("scail-studio",MODE_PRIVATE).getBoolean("backgroundConnectionEnabled",false)) {
      stopForeground(STOP_FOREGROUND_REMOVE);stopSelf(startId)
    }
  }

  override fun onTimeout(startId: Int, fgsType: Int) {
    BackgroundOperationStore.activeMonitors(this).forEach { row ->
      BackgroundOperationStore.update(this, row.optString("id")) {
        put("state", "deferred").put("message", "Android paused phone synchronization after its background-service time limit. Reopen SCAIL to reconnect; the PC job state is saved.")
          .put("updatedAt", System.currentTimeMillis())
      }
    }
    if(getSharedPreferences("scail-studio",MODE_PRIVATE).getBoolean("backgroundConnectionEnabled",false)) {
      getSharedPreferences("scail-studio",MODE_PRIVATE).edit().putString("backgroundConnectionState","paused_timeout").putLong("backgroundConnectionCheckedAt",System.currentTimeMillis()).apply()
      running.remove("connection-watch")?.cancel()
    }
    stopForeground(STOP_FOREGROUND_REMOVE)
    stopSelf(startId)
  }

  override fun onDestroy() { serviceScope.cancel(); super.onDestroy() }
}

/** Transfer worker used by UIDT JobScheduler on Android 14+, and the service fallback on older devices. */
internal object BackgroundTransferRunner {
  // A UIDT retry and the foreground-service fallback can overlap briefly. They
  // must never read/write the same staging file or upload the same operation
  // concurrently within this app process.
  private val runningOperations = ConcurrentHashMap.newKeySet<String>()

  suspend fun run(context: Context, operationId: String) {
    if (!runningOperations.add(operationId)) return
    try {
      runClaimed(context, operationId)
    } finally {
      runningOperations.remove(operationId)
    }
  }

  private suspend fun runClaimed(context: Context, operationId: String) {
    val row = BackgroundOperationStore.get(context, operationId) ?: return
    if (row.optString("state") in listOf("complete", "failed", "canceled")) return
    val prefs = context.getSharedPreferences("scail-studio", Context.MODE_PRIVATE)
    val endpoint = row.optString("endpoint").ifBlank { prefs.getString("endpoint", "").orEmpty() }
    val token = TokenVault.decrypt(prefs.getString("tokenCipher", "").orEmpty())
    if (endpoint.isBlank() || token.isBlank()) error("Reconnect to the PC and check pairing in Connect.")
    BackgroundOperationStore.update(context, operationId) {
      put("state", "running")
      put("phase", if (row.optString("transferKind") == "upload") "staging" else "downloading")
      put("message", if (row.optString("transferKind") == "upload") "Preparing selected media on this phone" else "Downloading requested file")
      put("updatedAt", System.currentTimeMillis())
    }
    try {
      when (row.optString("transferKind")) {
        "upload" -> {
          val file = stageUpload(context, row)
          BackgroundOperationStore.update(context, operationId) {
            put("phase", "uploading")
            put("message", "Uploading to PC")
            put("totalBytes", file.length())
            put("updatedAt", System.currentTimeMillis())
          }
          val bytes = withContext(Dispatchers.IO) {
            StudioApi.uploadFile(endpoint, token, row.getString("projectId"), row.getString("role"), file,
              row.getString("filename"), row.optBoolean("resumable", true)) { sent ->
              checkNotCanceled(context,operationId)
              BackgroundOperationStore.update(context, operationId) { put("transferredBytes", sent).put("totalBytes", file.length()).put("updatedAt", System.currentTimeMillis()) }
              notifyTransfer(context,operationId,sent,file.length())
            }
          }
          BackgroundOperationStore.update(context, operationId) { put("resultJson", bytes.decodeToString()).put("state", "complete").put("phase", "complete").put("progress", 1.0).put("message", "Upload complete").put("finishedAt", System.currentTimeMillis()) }
          File(File(context.filesDir,"transfer-staging"),"$operationId.media").delete()
          row.optString("sourcePath").takeIf { it.isNotBlank() }?.let(::File)?.delete()
        }
        "download" -> {
          val target = File(row.getString("targetPath"))
          withContext(Dispatchers.IO) {
            StudioApi.download(endpoint, token, row.getString("route"), target, row.optString("expectedSha256")) { sent, total ->
              checkNotCanceled(context,operationId)
              BackgroundOperationStore.update(context, operationId) { put("transferredBytes", sent).put("totalBytes", total).put("updatedAt", System.currentTimeMillis()) }
              notifyTransfer(context,operationId,sent,total)
            }
          }
          val saveUri = row.optString("saveUri")
          if (saveUri.isNotBlank()) withContext(Dispatchers.IO) {
            val out = context.contentResolver.openOutputStream(Uri.parse(saveUri), "wt") ?: error("The selected save location is no longer available. Choose Save again.")
            out.use { stream -> target.inputStream().use { it.copyTo(stream) } }
          }
          BackgroundOperationStore.update(context, operationId) { put("state", "complete").put("phase", "complete").put("progress", 1.0).put("localPath", target.absolutePath).put("message", "Download ready on this phone").put("finishedAt", System.currentTimeMillis()) }
        }
        else -> error("Unknown background transfer type")
      }
    } catch (e: CancellationException) { throw e }
    catch (e: Exception) {
      BackgroundOperationStore.update(context, operationId) {
        put("state", if (optBoolean("cancelRequested")) "canceled" else "queued").put("message", e.message.orEmpty().take(300)).put("updatedAt", System.currentTimeMillis())
      }
      throw e
    }
    if (Build.VERSION.SDK_INT < 34) {
      context.getSystemService(NotificationManager::class.java).notify(BackgroundNotifications.NOTIFICATION_ID,
        BackgroundNotifications.notification(context, "SCAIL · Transfer complete", "${row.optString("label", "Your file")} is ready on this phone."))
    }
  }

  private fun checkNotCanceled(context:Context,operationId:String) {
    if(BackgroundOperationStore.get(context,operationId)?.optBoolean("cancelRequested")==true)
      throw CancellationException("Transfer canceled")
  }

  private fun notifyTransfer(context:Context,operationId:String,sent:Long,total:Long) {
    val row=BackgroundOperationStore.get(context,operationId)?:return
    val pct=if(total>0)(sent*100L/total).toInt().coerceIn(0,99) else 0
    val title="SCAIL · ${row.optString("label","Transfer")}"
    val message=if(total>0)"${sent/1024/1024} of ${total/1024/1024} MB" else "${sent/1024} KB transferred"
    val id=if(Build.VERSION.SDK_INT>=34)operationId.hashCode() else BackgroundNotifications.NOTIFICATION_ID
    context.getSystemService(NotificationManager::class.java).notify(id,BackgroundNotifications.notification(context,title,message,pct,operationId,true))
  }

  private suspend fun stageUpload(context: Context, row: JSONObject): File = withContext(Dispatchers.IO) {
    val target = File(File(context.filesDir, "transfer-staging"), "${row.optString("id")}.media")
    if (target.isFile && target.length() > 0) return@withContext target
    val stagedSource=row.optString("sourcePath").takeIf { it.isNotBlank() }?.let(::File)
    target.parentFile?.mkdirs()
    val temp = File(target.parentFile, "${target.name}.tmp")
    if(stagedSource?.isFile==true) stagedSource.inputStream().use { source -> FileOutputStream(temp).use { output -> source.copyTo(output, 1024 * 1024); output.fd.sync() } }
    else {
      val uri = Uri.parse(row.getString("sourceUri"))
      val input = context.contentResolver.openInputStream(uri) ?: error("The selected media is no longer available. Choose it again; the existing PC media is unchanged.")
      input.use { source -> FileOutputStream(temp).use { output -> source.copyTo(output, 1024 * 1024); output.fd.sync() } }
    }
    if (target.exists()) target.delete()
    check(temp.renameTo(target)) { "Could not stage the selected media for background upload" }
    target
  }

  suspend fun persistPickerSelection(context:Context, uri:Uri, role:String, selectionId:String):File = withContext(Dispatchers.IO) {
    require(role=="reference" || role=="video")
    val directory=File(context.filesDir,"selected-media").apply { mkdirs() }
    val target=File(directory,"$role-$selectionId.media")
    if(target.isFile && target.length()>0) return@withContext target
    val temp=File(directory,".${target.name}.tmp")
    val input=context.contentResolver.openInputStream(uri) ?: error("Android could not reopen this selection. Choose the file again; your current PC media is unchanged.")
    input.use { source -> FileOutputStream(temp).use { output -> source.copyTo(output,1024*1024);output.fd.sync() } }
    check(temp.length()>0) { "The selected file is empty. Choose another file." }
    if(target.exists()) target.delete()
    check(temp.renameTo(target)) { "Could not save the selected file for upload. Choose it again." }
    target
  }
}

/** User-initiated transfer JobService required by Android 14+ for long explicit transfers. */
class BackgroundTransferJobService : JobService() {
  private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
  private val active = mutableMapOf<Int, Job>()
  override fun onStartJob(params: JobParameters): Boolean {
    val operationId = params.extras.getString("operationId").orEmpty()
    if (operationId.isBlank()) return false
    BackgroundNotifications.ensureChannel(this)
    val row = BackgroundOperationStore.get(this, operationId)
    val notification = BackgroundNotifications.notification(this, "SCAIL · ${row?.optString("label", "Transfer") ?: "Transfer"}", "Starting transfer…", 0, operationId, true)
    if (Build.VERSION.SDK_INT >= 34) setNotification(params, operationId.hashCode(), notification, JobService.JOB_END_NOTIFICATION_POLICY_DETACH)
    active[params.jobId] = scope.launch {
      try {
        BackgroundTransferRunner.run(this@BackgroundTransferJobService, operationId)
        jobFinished(params, false)
      } catch (e: CancellationException) { throw e }
      catch (_: Exception) { jobFinished(params, true) }
      finally { active.remove(params.jobId) }
    }
    return true
  }

  override fun onStopJob(params: JobParameters): Boolean {
    active.remove(params.jobId)?.cancel()
    val operationId = params.extras.getString("operationId").orEmpty()
    BackgroundOperationStore.update(this, operationId) {
      if (optString("state") == "running") put("state", "queued").put("message", "Transfer paused by Android; it will resume from saved progress.")
    }
    return true
  }

  override fun onDestroy() { scope.cancel(); super.onDestroy() }
}

internal object BackgroundTransferScheduler {
  // Picker staging of ordinary phone media takes seconds. A much older active
  // journal row means Android stopped the worker (for example when the app was
  // force-stopped) and its persisted schedulerSubmitted bit is no longer proof
  // that any worker will run.
  private const val STALE_TRANSFER_MS = 45_000L

  fun enqueue(context: Context, row: JSONObject): JSONObject {
    var operation = BackgroundOperationStore.newTransfer(context, row)
    val id = operation.optString("id")
    val now = System.currentTimeMillis()
    val age = (now - operation.optLong("updatedAt", operation.optLong("createdAt", now))).coerceAtLeast(0L)

    if (operation.optString("state") in listOf("running", "reconnecting") && age >= STALE_TRANSFER_MS) {
      BackgroundOperationStore.update(context, id) {
        put("state", "queued")
        put("schedulerSubmitted", false)
        put("recoveryAttempts", optInt("recoveryAttempts") + 1)
        put("message", "Resuming a transfer interrupted by Android; saved upload progress is retained.")
        put("updatedAt", now)
      }
      operation = BackgroundOperationStore.get(context, id) ?: operation
    }

    if (operation.optString("state") == "queued") {
      val queuedAge = (now - operation.optLong("updatedAt", operation.optLong("createdAt", now))).coerceAtLeast(0L)
      // A pending JobScheduler entry can itself be stranded. Re-submit the
      // same deterministic job ID after the stale interval; this replaces the
      // pending entry instead of creating duplicate scheduled jobs.
      val needsSubmit = !operation.optBoolean("schedulerSubmitted") || queuedAge >= STALE_TRANSFER_MS
      if (needsSubmit) {
        BackgroundOperationStore.update(context, id) {
          put("schedulerSubmitted", true)
          put("updatedAt", now)
        }
        operation = BackgroundOperationStore.get(context, id) ?: operation
        if (Build.VERSION.SDK_INT >= 34) scheduleUidt(context, operation)
        else BackgroundSyncService.startTransferFallback(context, id)
      }
    }
    return BackgroundOperationStore.get(context, id) ?: operation
  }

  private fun scheduleUidt(context: Context, operation: JSONObject) {
    val scheduler = context.getSystemService(JobScheduler::class.java)
    val id = (operation.optString("id").hashCode() and 0x7fffffff).coerceAtLeast(1)
    val extras = PersistableBundle().apply { putString("operationId", operation.optString("id")) }
    val builder = JobInfo.Builder(id, android.content.ComponentName(context, BackgroundTransferJobService::class.java))
      .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setExtras(extras)
    if (Build.VERSION.SDK_INT >= 34) {
      builder.setUserInitiated(true)
      val fileSize = operation.optLong("sizeBytes", 0L).coerceAtLeast(0L)
      val download = if (operation.optString("transferKind") == "download") fileSize else 0L
      val upload = if (operation.optString("transferKind") == "upload") fileSize else 0L
      builder.setEstimatedNetworkBytes(download, upload)
    }
    val result = scheduler.schedule(builder.build())
    if (result != JobScheduler.RESULT_SUCCESS) BackgroundSyncService.startTransferFallback(context, operation.optString("id"))
  }
}
