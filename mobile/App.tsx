// SALUS phone app, first brick: Home | wheel (driving mode) | Link.

import { createBottomTabNavigator } from '@react-navigation/bottom-tabs';
import { createNavigationContainerRef, NavigationContainer } from '@react-navigation/native';
import { StatusBar } from 'expo-status-bar';
import { useEffect } from 'react';
import { Text } from 'react-native';

import { WheelButton } from './src/components/WheelButton';
import type { DmsLink } from './src/link/DmsLink';
import { LinkProvider, useLinkSnapshot } from './src/link/LinkContext';
import { DrivingScreen } from './src/screens/DrivingScreen';
import { HomeScreen } from './src/screens/HomeScreen';
import { LinkScreen } from './src/screens/LinkScreen';

type Tabs = { Home: undefined; Drive: undefined; Link: undefined };

const Tab = createBottomTabNavigator<Tabs>();
const navigation = createNavigationContainerRef<Tabs>();
const URGENT = new Set(['ALERT', 'VERIFICATION', 'MRM_REQUESTED', 'DECELERATING', 'STOPPED']);

/** An alert must be seen: when one begins, the app switches to driving mode by itself. */
function OpenDrivingModeOnAlert() {
  const { status, dms } = useLinkSnapshot();
  const urgent = status === 'live' && dms !== null && URGENT.has(dms.state);
  useEffect(() => {
    if (urgent && navigation.isReady()) navigation.navigate('Drive');
  }, [urgent]);
  return null;
}

const glyph = (symbol: string) => () => <Text style={{ fontSize: 20 }}>{symbol}</Text>;

export default function App({ link }: { link?: DmsLink }) {
  return (
    <LinkProvider link={link}>
      <NavigationContainer ref={navigation}>
        <OpenDrivingModeOnAlert />
        <Tab.Navigator>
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
        </Tab.Navigator>
      </NavigationContainer>
      <StatusBar style="auto" />
    </LinkProvider>
  );
}
