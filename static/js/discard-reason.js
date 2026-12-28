(function () {
    'use strict';

    const reasons = [
        'Price Issue',
        'Purchased from Somewhere Else',
        'Not Planning to Buy Right Now',
        'Declined by MeVaChi',
        'None',
        'Others'
    ];

    function openDiscardReasonModal(recordType) {
        return new Promise(function (resolve) {

            let modal = document.getElementById('sharedDiscardReasonModal');

            if (!modal) {
                modal = document.createElement('div');
                modal.id = 'sharedDiscardReasonModal';

                modal.innerHTML = `
                    <div class="discard-modal-backdrop">
                        <div class="discard-modal-box" role="dialog"
                             aria-modal="true"
                             aria-labelledby="discardModalTitle">

                            <h5 id="discardModalTitle">Discard Reason</h5>

                            <p id="discardModalDescription">
                                Please select a reason.
                            </p>

                            <select id="sharedDiscardReasonSelect"
                                    class="form-select">
                                <option value="">Select a reason</option>
                                ${reasons.map(reason =>
                                    `<option value="${reason}">${reason}</option>`
                                ).join('')}
                            </select>

                            <textarea id="sharedDiscardOtherReason"
                                      class="form-control mt-3"
                                      rows="3"
                                      placeholder="Enter reason"
                                      style="display:none;"></textarea>

                            <div class="text-end mt-3">
                                <button type="button"
                                        id="discardModalCancel"
                                        class="btn btn-secondary">
                                    Cancel
                                </button>

                                <button type="button"
                                        id="discardModalConfirm"
                                        class="btn btn-danger ms-2">
                                    Continue
                                </button>
                            </div>
                        </div>
                    </div>
                `;

                const style = document.createElement('style');

                style.textContent = `
                    .discard-modal-backdrop {
                        position: fixed;
                        inset: 0;
                        background: rgba(0,0,0,.55);
                        z-index: 100000;
                        display: flex;
                        align-items: center;
                        justify-content: center;
                        padding: 16px;
                    }

                    .discard-modal-box {
                        background: white;
                        color: #212529;
                        width: 100%;
                        max-width: 450px;
                        padding: 24px;
                        border-radius: 12px;
                        box-shadow: 0 10px 35px rgba(0,0,0,.25);
                    }

                    .discard-modal-box h5 {
                        margin-bottom: 12px;
                    }
                `;

                document.head.appendChild(style);
                document.body.appendChild(modal);
            }

            const select = modal.querySelector('#sharedDiscardReasonSelect');
            const otherInput = modal.querySelector('#sharedDiscardOtherReason');
            const cancelButton = modal.querySelector('#discardModalCancel');
            const confirmButton = modal.querySelector('#discardModalConfirm');
            const description = modal.querySelector('#discardModalDescription');

            let completed = false;

            description.textContent =
                'Select why this ' + recordType + ' is being discarded.';

            select.value = '';
            otherInput.value = '';
            otherInput.style.display = 'none';
            modal.style.display = 'block';

            function finish(value) {
                if (completed) return;

                completed = true;
                modal.style.display = 'none';

                select.removeEventListener('change', handleChange);
                cancelButton.removeEventListener('click', handleCancel);
                confirmButton.removeEventListener('click', handleConfirm);

                resolve(value);
            }

            function handleChange() {
                const isOthers = select.value === 'Others';

                otherInput.style.display = isOthers ? 'block' : 'none';

                if (isOthers) {
                    otherInput.focus();
                }
            }

            function handleCancel() {
                finish(null);
            }

            function handleConfirm() {
                const selected = select.value;

                if (!selected) {
                    alert('Please select a discard reason.');
                    return;
                }

                if (selected === 'Others') {
                    const otherText = otherInput.value.trim();

                    if (!otherText) {
                        alert('Please enter the reason.');
                        otherInput.focus();
                        return;
                    }

                    finish('Others: ' + otherText);
                    return;
                }

                finish(selected);
            }

            select.addEventListener('change', handleChange);
            cancelButton.addEventListener('click', handleCancel);
            confirmButton.addEventListener('click', handleConfirm);
        });
    }

    window.openDiscardReasonModal = openDiscardReasonModal;

    window.requestDiscardReason = function (form, recordType) {

        if (form.dataset.discardReasonReady === '1') {
            delete form.dataset.discardReasonReady;
            return true;
        }

        openDiscardReasonModal(recordType).then(function (reason) {

            if (reason === null) return;

            const input = form.querySelector(
                'input[name="discard_reason"]'
            );

            if (!input) {
                alert('Discard reason field is missing.');
                return;
            }

            input.value = reason;
            form.dataset.discardReasonReady = '1';
            form.requestSubmit();
        });

        return false;
    };

})();
