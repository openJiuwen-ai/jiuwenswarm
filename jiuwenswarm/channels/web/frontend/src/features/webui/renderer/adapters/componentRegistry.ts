import { createRendererRegistry } from '../types.ts';
import { WebUIBox } from './webuiBox/WebUIBox.tsx';
import { WebUITitle } from './webuiTitle/WebUITitle.tsx';
import { WebUIText } from './webuiText/WebUIText.tsx';
import { WebUIButton } from './webuiButton/WebUIButton.tsx';
import { WebUIInput } from './webuiInput/WebUIInput.tsx';
import { WebUITextArea } from './webuiTextArea/WebUITextArea.tsx';
import { WebUICheckbox } from './webuiCheckbox/WebUICheckbox.tsx';
import { WebUIModal } from './webuiModal/WebUIModal.tsx';
import { WebUIPopover } from './webuiPopover/WebUIPopover.tsx';
import { WebUISwitch } from './webuiSwitch/WebUISwitch.tsx';
import { WebUISelect } from './webuiSelect/WebUISelect.tsx';
import { WebUITreeSelect } from './webuiTreeSelect/WebUITreeSelect.tsx';
import { WebUISlider } from './webuiSlider/WebUISlider.tsx';
import { WebUITabs } from './webuiTabs/WebUITabs.tsx';
import { WebUIEmpty } from './webuiEmpty/WebUIEmpty.tsx';
import { WebUIImage } from './webuiImage/WebUIImage.tsx';
import { WebUIDivider } from './webuiDivider/WebUIDivider.tsx';
import { WebUICard } from './webuiCard/WebUICard.tsx';
import { WebUITag } from './webuiTag/WebUITag.tsx';
import { WebUIPanel } from './webuiPanel/WebUIPanel.tsx';
import { WebUIFileTree } from './webuiFileTree/WebUIFileTree.tsx';
import { WebUIFilePreview } from './webuiFilePreview/WebUIFilePreview.tsx';
import { WebUIIframe } from './webuiIframe/WebUIIframe.tsx';
import { WebUIAvatar } from './webuiAvatar/WebUIAvatar.tsx';
import { WebUIForm, WebUIFormItem } from './webuiForm/WebUIForm.tsx';
import { WebUIDropdown } from './webuiDropdown/WebUIDropdown.tsx';
import { WebUIIcon } from './webuiIcon/WebUIIcon.tsx';
import { WebUIMediaSurface } from './webuiMediaSurface/WebUIMediaSurface.tsx';
import { WebUIModeItem } from './webuiModeItem/WebUIModeItem.tsx';
import { WebUIMenuItem } from './webuiMenuItem/WebUIMenuItem.tsx';
import { WebUIFileImport } from './webuiFileImport/WebUIFileImport.tsx';
import { WebUIApplicationSurface } from './webuiApplicationSurface/WebUIApplicationSurface.tsx';

export function createComponentRendererRegistry() {
  return createRendererRegistry({
    Box: WebUIBox,
    Text: WebUIText,
    Title: WebUITitle,
    Button: WebUIButton,
    Input: WebUIInput,
    'Input.Password': WebUIInput,
    TextArea: WebUITextArea,
    Checkbox: WebUICheckbox,
    Modal: WebUIModal,
    Popover: WebUIPopover,
    Switch: WebUISwitch,
    Select: WebUISelect,
    // The owning selector renders the option with its own menu rows.
    SelectItem: () => null,
    TreeSelect: WebUITreeSelect,
    Slider: WebUISlider,
    Tabs: WebUITabs,
    Empty: WebUIEmpty,
    Image: WebUIImage,
    Divider: WebUIDivider,
    Card: WebUICard,
    Tag: WebUITag,
    Panel: WebUIPanel,
    FileTree: WebUIFileTree,
    FilePreview: WebUIFilePreview,
    Iframe: WebUIIframe,
    Avatar: WebUIAvatar,
    Form: WebUIForm,
    'Form.Item': WebUIFormItem,
    Dropdown: WebUIDropdown,
    Icon: WebUIIcon,
    MediaSurface: WebUIMediaSurface,
    ModeItem: WebUIModeItem,
    MenuItem: WebUIMenuItem,
    FileImport: WebUIFileImport,
    ApplicationSurface: WebUIApplicationSurface,
  });
}

export const componentRendererRegistry = createComponentRendererRegistry();
