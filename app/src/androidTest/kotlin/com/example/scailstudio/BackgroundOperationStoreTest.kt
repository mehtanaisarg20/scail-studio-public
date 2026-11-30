package com.example.scailstudio

import android.content.Context
import android.content.Intent
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.After
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.CountDownLatch
import java.net.ServerSocket
import java.util.concurrent.TimeUnit
import java.io.File
import java.io.ByteArrayOutputStream
import java.security.MessageDigest

@RunWith(AndroidJUnit4::class)
class BackgroundOperationStoreTest {
  private val context: Context = ApplicationProvider.getApplicationContext()
  private var previousJournal="[]"
  private var previousEndpoint:String?=null
  private var previousTokenCipher:String?=null
  private var testDownload:File?=null

  @Before fun clearJournal() {
    val journal=context.getSharedPreferences("scail-background-operations",Context.MODE_PRIVATE)
    previousJournal=journal.getString("rows","[]")?:"[]"
    journal.edit().clear().commit()
    val prefs=context.getSharedPreferences("scail-studio",Context.MODE_PRIVATE)
    previousEndpoint=prefs.getString("endpoint",null);previousTokenCipher=prefs.getString("tokenCipher",null)
  }

  @After fun restoreEmulatorState() {
    context.stopService(Intent(context,BackgroundSyncService::class.java))
    context.getSharedPreferences("scail-background-operations",Context.MODE_PRIVATE).edit().putString("rows",previousJournal).commit()
    val edit=context.getSharedPreferences("scail-studio",Context.MODE_PRIVATE).edit()
    if(previousEndpoint==null)edit.remove("endpoint") else edit.putString("endpoint",previousEndpoint)
    if(previousTokenCipher==null)edit.remove("tokenCipher") else edit.putString("tokenCipher",previousTokenCipher)
    edit.commit();testDownload?.delete()
  }

  @Test fun monitorAcceptanceIsDurableAndIdempotent() {
    val first = BackgroundOperationStore.newMonitor(context, "https://pc.invalid", "project-a", "job-a")
    val second = BackgroundOperationStore.newMonitor(context, "https://pc.invalid", "project-a", "job-a")
    assertEquals(first.optString("id"), second.optString("id"))
    BackgroundOperationStore.update(context, first.getString("id")) {
      put("state", "running").put("stage", "sampling").put("progress", 0.42)
    }
    val restored = BackgroundOperationStore.get(context, first.getString("id"))
    assertNotNull(restored)
    assertEquals("running", restored!!.optString("state"))
    assertEquals("sampling", restored.optString("stage"))
    assertEquals(0.42, restored.optDouble("progress"), 0.0001)
  }

  @Test fun repeatedTransferIntentReturnsOneSavedOperation() {
    val fields = JSONObject().put("type", "transfer").put("transferKind", "download")
      .put("intentKey", "artifact-7:sha-256").put("state", "queued")
    val first = BackgroundOperationStore.newTransfer(context, fields)
    BackgroundOperationStore.update(context, first.getString("id")) {
      put("state", "running").put("transferredBytes", 8192L).put("totalBytes", 16384L)
    }
    val retry = BackgroundOperationStore.newTransfer(context, fields)
    assertEquals(first.getString("id"), retry.getString("id"))
    assertEquals(8192L, BackgroundOperationStore.get(context, retry.getString("id"))!!.optLong("transferredBytes"))
  }

  @Test fun completedUploadSurvivesFullHistory() {
    BackgroundOperationStore.put(context, JSONObject().put("id", "upload").put("state", "running").put("type", "transfer"))
    repeat(45) { i -> BackgroundOperationStore.put(context, JSONObject().put("id", "old-$i").put("state", "complete")) }
    BackgroundOperationStore.update(context, "upload") { put("state", "complete").put("resultJson", "confirmed") }
    val upload = BackgroundOperationStore.get(context, "upload")
    assertNotNull(upload)
    assertEquals("confirmed", upload!!.optString("resultJson"))
  }

  @Test fun concurrentProgressWritesDoNotLoseUpdates() {
    val row = JSONObject().put("id", "counter").put("type", "monitor").put("state", "running").put("value", 0)
    BackgroundOperationStore.put(context, row)
    val threads = 4
    val rounds = 40
    val ready = CountDownLatch(threads)
    val start = CountDownLatch(1)
    val done = CountDownLatch(threads)
    repeat(threads) {
      Thread {
        ready.countDown()
        start.await()
        repeat(rounds) { BackgroundOperationStore.update(context, "counter") { put("value", optInt("value") + 1) } }
        done.countDown()
      }.start()
    }
    ready.await()
    start.countDown()
    done.await()
    assertEquals(threads * rounds, BackgroundOperationStore.get(context, "counter")!!.optInt("value"))
  }

  @Test fun monitorFinishesAndCachesStateWhileAppIsBackgrounded() {
    val server=FakeCompanion().apply{start()}
    val appPrefs=context.getSharedPreferences("scail-studio",Context.MODE_PRIVATE)
    appPrefs.edit().putString("endpoint","http://127.0.0.1:${server.port}")
      .putString("tokenCipher",TokenVault.encrypt("test-token")).commit()
    try {
      val operation=BackgroundOperationStore.newMonitor(context,"http://127.0.0.1:${server.port}","project-test","job-test")
      BackgroundSyncService.startMonitor(context,operation.getString("id"))
      assertTrue("The service did not poll the PC job",server.firstJobPoll.await(15,TimeUnit.SECONDS))

      context.startActivity(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
      Thread.sleep(500)
      server.allowCompletion.countDown()
      val deadline=System.currentTimeMillis()+30000
      var restored=BackgroundOperationStore.get(context,operation.getString("id"))
      while(System.currentTimeMillis()<deadline && restored?.optString("state")!="complete") {
        Thread.sleep(250)
        restored=BackgroundOperationStore.get(context,operation.getString("id"))
      }
      assertNotNull(restored)
      assertEquals("complete",restored!!.optString("state"))
      assertTrue(server.jobPolls>=2)
      assertTrue(restored.optLong("lastSyncAt")>0L)
      val previewKey="project-test|raw|test-artifact|source-rendered-first-v2"
      var cachedPreview=ResultPreviewDiskCache.load(context,previewKey)
      val previewDeadline=System.currentTimeMillis()+10000
      while(cachedPreview==null && System.currentTimeMillis()<previewDeadline) {
        Thread.sleep(100)
        cachedPreview=ResultPreviewDiskCache.load(context,previewKey)
      }
      assertNotNull("The immutable output preview was not cached after background asset sync",cachedPreview)
    } finally {
      server.allowCompletion.countDown()
      server.close()
      context.stopService(Intent(context,BackgroundSyncService::class.java))
    }
  }

  @Test fun backgroundMonitorRecoversAfterForcedDoze() {
    val server=FakeCompanion().apply{start()}
    val appPrefs=context.getSharedPreferences("scail-studio",Context.MODE_PRIVATE)
    appPrefs.edit().putString("endpoint","http://127.0.0.1:${server.port}")
      .putString("tokenCipher",TokenVault.encrypt("test-token")).commit()
    val instrumentation=InstrumentationRegistry.getInstrumentation()
    try {
      val operation=BackgroundOperationStore.newMonitor(context,"http://127.0.0.1:${server.port}","project-test","job-test")
      BackgroundSyncService.startMonitor(context,operation.getString("id"))
      assertTrue("The monitor did not start before Doze",server.firstJobPoll.await(15,TimeUnit.SECONDS))
      context.startActivity(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
      Thread.sleep(500)
      val dozeCommand=instrumentation.uiAutomation.executeShellCommand("cmd deviceidle force-idle")
      val dozeResult=android.os.ParcelFileDescriptor.AutoCloseInputStream(dozeCommand).bufferedReader().use{it.readText()}
      assertTrue("Emulator could not enter forced idle: $dozeResult",!dozeResult.contains("Error",ignoreCase=true))
      server.allowCompletion.countDown()
      Thread.sleep(4000)
      val stateInDoze=BackgroundOperationStore.get(context,operation.getString("id"))?.optString("state")
      android.util.Log.i("SCAIL_BG_TEST","Forced-Doze monitor state before unforce: $stateInDoze")
      instrumentation.uiAutomation.executeShellCommand("cmd deviceidle unforce").close()
      val deadline=System.currentTimeMillis()+30000
      var restored=BackgroundOperationStore.get(context,operation.getString("id"))
      while(System.currentTimeMillis()<deadline && restored?.optString("state")!="complete") {
        Thread.sleep(250)
        restored=BackgroundOperationStore.get(context,operation.getString("id"))
      }
      assertNotNull(restored)
      assertEquals("Background monitor did not reconcile after leaving Doze (state in Doze: $stateInDoze)","complete",restored!!.optString("state"))
    } finally {
      runCatching{instrumentation.uiAutomation.executeShellCommand("cmd deviceidle unforce").close()}
      server.allowCompletion.countDown()
      server.close()
      context.stopService(Intent(context,BackgroundSyncService::class.java))
    }
  }

  @Test fun android14TransferJobDownloadsAndVerifiesTheRequestedArtifact() {
    val payload=ByteArray(192*1024){index->(index%251).toByte()}
    val server=FakeCompanion(payload).apply{start()}
    val endpoint="http://127.0.0.1:${server.port}"
    context.getSharedPreferences("scail-studio",Context.MODE_PRIVATE).edit()
      .putString("endpoint",endpoint).putString("tokenCipher",TokenVault.encrypt("test-token")).commit()
    try {
      context.startActivity(Intent(context,MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
      Thread.sleep(800)
      val target=File(context.cacheDir,"background-transfer-test.bin");testDownload=target
      val sha=MessageDigest.getInstance("SHA-256").digest(payload).joinToString(""){"%02x".format(it)}
      val operation=BackgroundTransferScheduler.enqueue(context,JSONObject().put("type","transfer").put("transferKind","download")
        .put("endpoint",endpoint).put("projectId","project-test").put("route","/file").put("targetPath",target.absolutePath)
        .put("expectedSha256",sha).put("sizeBytes",payload.size).put("label","Test download").put("intentKey","test-download-intent"))
      val deadline=System.currentTimeMillis()+30000
      var restored=BackgroundOperationStore.get(context,operation.getString("id"))
      while(System.currentTimeMillis()<deadline && restored?.optString("state")!="complete") {
        Thread.sleep(200);restored=BackgroundOperationStore.get(context,operation.getString("id"))
      }
      assertNotNull(restored)
      assertEquals("complete",restored!!.optString("state"))
      assertArrayEquals(payload,target.readBytes())
    } finally { server.close() }
  }

  private class FakeCompanion(private val transferPayload:ByteArray?=null):Thread("scail-fake-companion") {
    private val socket=ServerSocket(0)
    private val previewPayload=ByteArrayOutputStream().use { output ->
      val bitmap=android.graphics.Bitmap.createBitmap(2,2,android.graphics.Bitmap.Config.ARGB_8888)
      bitmap.eraseColor(android.graphics.Color.MAGENTA)
      bitmap.compress(android.graphics.Bitmap.CompressFormat.PNG,100,output)
      bitmap.recycle()
      output.toByteArray()
    }
    val port:Int get()=socket.localPort
    val firstJobPoll=CountDownLatch(1)
    val allowCompletion=CountDownLatch(1)
    @Volatile var jobPolls=0
    @Volatile private var closed=false

    override fun run() {
      while(!closed) {
        val client=try{socket.accept()}catch(_:Exception){return}
        client.use { connection ->
          val reader=connection.getInputStream().bufferedReader()
          val first=reader.readLine().orEmpty()
          while(reader.readLine().orEmpty().isNotEmpty()){}
          val route=first.split(' ').getOrNull(1).orEmpty()
          val body:ByteArray=when {
            route=="/file" && transferPayload!=null -> transferPayload
            route=="/preview.png" -> previewPayload
            route=="/api/v1/output-artifacts/test-artifact/previews" -> """{"width":2,"height":2,"frames":[{"url":"/preview.png","timestampSeconds":0.25}]}""".toByteArray()
            route=="/api/v1/jobs/job-test" -> {
              jobPolls++
              firstJobPoll.countDown()
              (if(allowCompletion.count==0L) """{"job":{"id":"job-test","project_id":"project-test","kind":"render","status":"complete","created":1,"stage":"complete","message":"Complete","progress":1}}"""
              else """{"job":{"id":"job-test","project_id":"project-test","kind":"render","status":"running","created":1,"stage":"sampling","message":"Sampling","progress":0.5}}""").toByteArray()
            }
            route=="/api/v1/jobs" -> "[]".toByteArray()
            route=="/api/v1/projects/project-test" -> """{"id":"project-test","output_artifacts":[{"id":"test-artifact","kind":"raw"}],"mask_ready":false}""".toByteArray()
            else -> "{}".toByteArray()
          }
          connection.getOutputStream().apply {
            write("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: ${body.size}\r\nConnection: close\r\n\r\n".toByteArray())
            write(body);flush()
          }
        }
      }
    }
    fun close(){closed=true;runCatching{socket.close()};interrupt()}
  }
}
