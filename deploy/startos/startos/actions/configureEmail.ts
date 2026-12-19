import { smtpPrefill } from '@start9labs/start-sdk'
import { storeJson } from '../fileModels/store.json'
import { i18n } from '../i18n'
import { sdk } from '../sdk'

const { InputSpec } = sdk

export const inputSpec = InputSpec.of({
  smtp: sdk.inputSpecConstants.smtpInputSpec,
})

export const configureEmail = sdk.Action.withInput(
  'configure-email',

  async () => ({
    name: i18n('Configure Email'),
    description: i18n(
      'Choose the mail server Quill uses to send meeting notes and follow-ups by email: the StartOS system SMTP, a custom server, or none. Quill sends email only to the addresses you set in the web app.',
    ),
    warning: null,
    allowedStatuses: 'any',
    group: i18n('Configuration'),
    visibility: 'enabled',
  }),

  inputSpec,

  async () => ({
    smtp: smtpPrefill(await storeJson.read((s) => s.smtp).once()),
  }),

  async ({ effects, input }) => {
    await storeJson.merge(effects, { smtp: input.smtp })
  },
)
