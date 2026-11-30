/*
 * Copyright 2026 The Android Open Source Project
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     https://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

package com.example.scailstudio.ui.theme

import android.os.Build
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.graphics.Color

private val DarkColorScheme = darkColorScheme(
    primary = primaryDark,
    primaryContainer = primaryContainerDark,
    secondary = secondaryDark,
    tertiary = tertiaryDark,
    background = Color(0xFF10181D), surface = Color(0xFF10181D), onSurface = Color(0xFFE6EEF2),
    surfaceContainerLow = Color(0xFF172229), surfaceContainer = Color(0xFF1C2931),
    surfaceContainerHigh = Color(0xFF24343D), surfaceContainerHighest = Color(0xFF2C3F49),
    secondaryContainer = Color(0xFF294351), onSecondaryContainer = Color(0xFFD3EAF6),
    onPrimaryContainer = Color(0xFFE5F5FF), outlineVariant = Color(0xFF344A56)
)

private val LightColorScheme = lightColorScheme(
    primary = primaryLight,
    primaryContainer = primaryContainerLight,
    secondary = secondaryLight,
    tertiary = tertiaryLight,
    background = Color(0xFFF7FAFC), surface = Color(0xFFFFFFFF), onSurface = Color(0xFF17252E),
    surfaceContainerLow = Color(0xFFF0F5F8), surfaceContainer = Color(0xFFEAF1F5),
    surfaceContainerHigh = Color(0xFFE3EDF2), surfaceContainerHighest = Color(0xFFDAE7EE),
    secondaryContainer = Color(0xFFDAEBF3), onSecondaryContainer = Color(0xFF20495D),
    onPrimaryContainer = Color.White, outlineVariant = Color(0xFFCEDFE8)
)

@Composable
fun SCAILStudioTheme(
    darkTheme: Boolean = isSystemInDarkTheme(),
    // Dynamic color is available on Android 12+
    dynamicColor: Boolean = false,
    content: @Composable () -> Unit
) {
    val colorScheme = when {
        dynamicColor && Build.VERSION.SDK_INT >= Build.VERSION_CODES.S -> {
            val context = LocalContext.current
            if (darkTheme) dynamicDarkColorScheme(context) else dynamicLightColorScheme(context)
        }
        darkTheme -> DarkColorScheme
        else -> LightColorScheme
    }

    MaterialTheme(
        colorScheme = colorScheme,
        typography = Typography,
        content = content
    )
}
