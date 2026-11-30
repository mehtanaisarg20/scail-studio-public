package com.example.scailstudio

import android.content.Context
import android.graphics.Bitmap
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.Build
import android.provider.OpenableColumns
import android.graphics.BitmapFactory

internal data class MediaSelectionMetadata(
    val displayName:String,
    val sizeBytes:Long,
    val width:Int=0,
    val height:Int=0,
    val durationMs:Long=0,
    val videoPreview:Bitmap?=null
)

internal fun inspectSelectedMedia(context:Context,uri:Uri,role:String):MediaSelectionMetadata {
    var name=uri.lastPathSegment?.substringAfterLast('/')?.ifBlank { null } ?: if(role=="video") "Driving video" else "Reference photo"
    var size=0L
    runCatching { context.contentResolver.query(uri,arrayOf(OpenableColumns.DISPLAY_NAME,OpenableColumns.SIZE),null,null,null)?.use { cursor ->
        if(cursor.moveToFirst()) {
            val nameIndex=cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
            val sizeIndex=cursor.getColumnIndex(OpenableColumns.SIZE)
            if(nameIndex>=0) cursor.getString(nameIndex)?.takeIf{it.isNotBlank()}?.let{name=it}
            if(sizeIndex>=0) size=cursor.getLong(sizeIndex).coerceAtLeast(0L)
        }
    } }
    if(role!="video") return MediaSelectionMetadata(name,size)
    var width=0;var height=0;var duration=0L;var preview:Bitmap?=null
    val retriever=MediaMetadataRetriever()
    try {
        retriever.setDataSource(context,uri)
        width=retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH)?.toIntOrNull()?:0
        height=retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT)?.toIntOrNull()?:0
        duration=retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull()?.coerceAtLeast(0L)?:0L
        preview=if(Build.VERSION.SDK_INT>=27) retriever.getScaledFrameAtTime(0,MediaMetadataRetriever.OPTION_CLOSEST_SYNC,720,480)
          else retriever.getFrameAtTime(0,MediaMetadataRetriever.OPTION_CLOSEST_SYNC)
        if(preview!=null && maxOf(preview.width,preview.height)>720) {
            val scale=720f/maxOf(preview.width,preview.height)
            preview=Bitmap.createScaledBitmap(preview,(preview.width*scale).toInt().coerceAtLeast(1),(preview.height*scale).toInt().coerceAtLeast(1),true)
        }
    } finally { runCatching { retriever.release() } }
    return MediaSelectionMetadata(name,size,width,height,duration,preview)
}

internal fun decodePickerPreview(context:Context,uri:Uri,maxEdge:Int=1440):Bitmap? {
    val resolver=context.contentResolver
    val bounds=BitmapFactory.Options().apply { inJustDecodeBounds=true }
    resolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it,null,bounds) }
    if(bounds.outWidth<=0 || bounds.outHeight<=0) return null
    var sample=1
    while(maxOf(bounds.outWidth/sample,bounds.outHeight/sample)>maxEdge) sample*=2
    val options=BitmapFactory.Options().apply { inSampleSize=sample.coerceAtLeast(1);inPreferredConfig=Bitmap.Config.RGB_565 }
    return resolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it,null,options) }
}

internal fun formatMediaBytes(bytes:Long):String = when {
    bytes<=0L -> "Size unavailable"
    bytes<1024L -> "$bytes B"
    bytes<1024L*1024L -> "${"%.0f".format(bytes/1024.0)} KB"
    bytes<1024L*1024L*1024L -> "${"%.1f".format(bytes/(1024.0*1024.0))} MB"
    else -> "${"%.2f".format(bytes/(1024.0*1024.0*1024.0))} GB"
}

internal fun formatMediaDuration(durationMs:Long):String {
    val total=(durationMs.coerceAtLeast(0L)/1000L).toInt()
    val hours=total/3600;val minutes=(total%3600)/60;val seconds=total%60
    return if(hours>0) "%d:%02d:%02d".format(hours,minutes,seconds) else "%d:%02d".format(minutes,seconds)
}
