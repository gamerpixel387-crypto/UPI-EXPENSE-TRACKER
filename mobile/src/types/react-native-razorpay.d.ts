declare module 'react-native-razorpay' {
  export interface CheckoutOptions {
    key: string;
    subscription_id?: string;
    name: string;
    description?: string;
    prefill?: { contact?: string; email?: string };
    theme?: { color?: string };
    [key: string]: unknown;
  }
  export interface CheckoutSuccess {
    razorpay_payment_id: string;
    razorpay_subscription_id?: string;
    razorpay_signature?: string;
  }
  const RazorpayCheckout: {
    open(options: CheckoutOptions): Promise<CheckoutSuccess>;
  };
  export default RazorpayCheckout;
}
