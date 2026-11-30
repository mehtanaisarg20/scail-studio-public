package com.example.scailstudio.ui.main

import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.example.scailstudio.MainActivity
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

/** Smoke tests for the actual studio activity and its three primary destinations. */
class MainScreenTest {
  @get:Rule val composeTestRule = createAndroidComposeRule<MainActivity>()

  @Test
  fun launchesRestoredStudioAndNavigatesBetweenPrimaryTabs() {
    composeTestRule.onNodeWithText("SCAIL Studio").assertExists()
    composeTestRule.onNodeWithText("Create your video").assertExists()

    composeTestRule.onNodeWithText("Jobs").performClick()
    composeTestRule.waitForIdle()
    assertEquals(2, composeTestRule.onAllNodesWithText("Jobs").fetchSemanticsNodes().size)

    composeTestRule.onNodeWithText("Results").performClick()
    composeTestRule.waitForIdle()
    assertEquals(2, composeTestRule.onAllNodesWithText("Results").fetchSemanticsNodes().size)

    composeTestRule.onNodeWithText("Clips").performClick()
    composeTestRule.waitForIdle()
    composeTestRule.onNodeWithText("Clip catalog").assertExists()
    composeTestRule.onNodeWithText("Save this reviewed clip").assertExists()

    composeTestRule.onNodeWithText("Create").performClick()
    composeTestRule.onNodeWithText("Create your video").assertExists()
  }
}
