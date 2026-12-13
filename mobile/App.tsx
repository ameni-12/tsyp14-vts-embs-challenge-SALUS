// SALUS phone app: Home | wheel (driving mode) | Link, plus the first-aid library opened from Home.

import { createBottomTabNavigator } from '@react-navigation/bottom-tabs';
import { createNavigationContainerRef, NavigationContainer } from '@react-navigation/native';
import { StatusBar } from 'expo-status-bar';
import { useEffect } from 'react';
import { Pressable, Text } from 'react-native';

import { WheelButton } from './src/components/WheelButton';
import type { DmsLink } from './src/link/DmsLink';
import { LinkProvider, useLinkSnapshot } from './src/link/LinkContext';
import { DrivingScreen } from './src/screens/DrivingScreen';
import { FirstAidScreen } from './src/screens/FirstAidScreen';
import { HomeScreen } from './src/screens/HomeScreen';
import { LinkScreen } from './src/screens/LinkScreen';
import { isUrgent } from './src/state/view';
import { colors } from './src/ui/theme';

type Tabs = { Home: undefined; Drive: undefined; Link: undefined; FirstAid: undefined };

const Tab = createBottomTabNavigator<Tabs>();
const navigation = createNavigationContainerRef<Tabs>();

/** An alert must be seen: when one begins, the app switches to driving mode by itself. */
function OpenDrivingModeOnAlert() {
  const urgent = isUrgent(useLinkSnapshot());
  useEffect(() => {
    if (urgent && navigation.isReady()) navigation.navigate('Drive');
  }, [urgent]);
  return null;
}

const glyph =
  (symbol: string) =>
  ({ color }: { color: string }) => <Text style={{ fontSize: 22, color }}>{symbol}</Text>;

const backHome = () => (
  <Pressable
    accessibilityRole="button"
    accessibilityLabel="Back to Home"
    onPress={() => navigation.isReady() && navigation.navigate('Home')}
    style={{ minHeight: 48, minWidth: 48, justifyContent: 'center', paddingHorizontal: 16 }}
  >
    <Text style={{ fontSize: 17, color: colors.accent }}>‹ Home</Text>
  </Pressable>
);

export default function App({ link }: { link?: DmsLink }) {
  return (
    <LinkProvider link={link}>
      <NavigationContainer ref={navigation}>
        <OpenDrivingModeOnAlert />
        <Tab.Navigator
          screenOptions={{
            tabBarActiveTintColor: colors.accent,
            tabBarInactiveTintColor: colors.secondary,
            headerStyle: { backgroundColor: colors.background },
            headerShadowVisible: false,
            headerTitleStyle: { color: colors.text, fontWeight: '700' },
          }}
        >
          <Tab.Screen
            name="Home"
            component={HomeScreen}
            options={{ title: 'SALUS', tabBarLabel: 'Home', tabBarAccessibilityLabel: 'Home', tabBarIcon: glyph('⌂') }}
          />
          <Tab.Screen
            name="Drive"
            component={DrivingScreen}
            options={{
              headerShown: false,
              tabBarStyle: { display: 'none' }, // driving mode fills the screen
              tabBarButton: (props) => <WheelButton {...props} />,
            }}
          />
          <Tab.Screen
            name="Link"
            component={LinkScreen}
            options={{ tabBarAccessibilityLabel: 'Link', tabBarIcon: glyph('⇄') }}
          />
          <Tab.Screen
            name="FirstAid"
            component={FirstAidScreen}
            options={{
              title: 'First aid',
              headerLeft: backHome,
              tabBarItemStyle: { display: 'none' }, // opened from Home, not a tab of its own
              tabBarButton: () => null,
            }}
          />
        </Tab.Navigator>
      </NavigationContainer>
      <StatusBar style="auto" />
    </LinkProvider>
  );
}
